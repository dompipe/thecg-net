"""Front and back sides show on every card view, and overall grades say estimate."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, pictures, profiles, scales  # noqa: E402
from PIL import Image  # noqa: E402


def small_png(color) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (300, 420), color).save(buf, "PNG")
    return buf.getvalue()


class CardSidesTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._env = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.profile = {"id": "u1", "email": "u1@example.com", "name": "User One"}
        profiles.save_profile(self.profile)
        self.key = profiles.key("u1")
        self.client = web.app.test_client()
        with self.client.session_transaction() as sess:
            sess["user"] = self.profile
            sess["agreed"] = agreements.JOIN_VERSION
        subs = {"centering": 9.5, "corners": 9.5, "edges": 9.5, "surface": 9.5}
        for side, color in (("front", (200, 30, 30)), ("back", (30, 30, 200))):
            photo = pictures.save("u1", small_png(color), side)
            accounts.add("u1", {
                "game": "pokemon", "set": "Base Set", "number": "4", "name": "Charizard",
                "year": "1999", "scale": "bgs", "grade": 9.5, "subgrades": subs,
                "side": side, "photo": photo.name, "flaws": [], "breakdown": {},
            }, side=side)
        self.cards = {card["side"]: card for card in accounts.read("u1")}
        for card in self.cards.values():
            accounts.set_for_sale("u1", card["id"], True)

    def test_search_default_view_shows_both_sides_and_the_estimate_option(self):
        html = self.client.get("/search").get_data(as_text=True)
        self.assertIn("view-overall", html)
        self.assertIn("Front side", html)
        self.assertIn("Back side", html)
        self.assertIn("Overall grade (estimate) only", html)
        self.assertIn("(estimate)", html)

    def test_list_trade_and_dashboard_show_the_back_side(self):
        for path in ("/trade", "/list"):
            html = self.client.get(path).get_data(as_text=True)
            self.assertIn("Front side", html, path)
            self.assertIn("Back side", html, path)
            self.assertIn("(estimate)", html, path)
        html = self.client.get("/dashboard").get_data(as_text=True)
        self.assertIn("Overall grade (estimate)", html)
        self.assertIn("Back side", html)

    def test_detail_page_shows_back_side_and_the_other_side_photo(self):
        front, back = self.cards["front"], self.cards["back"]
        html = self.client.get("/trade/card/%s/%s" % (self.key, front["id"])).get_data(as_text=True)
        self.assertIn("Front side", html)
        self.assertIn("Back side", html)
        self.assertIn("detail-other-photo", html)
        self.assertIn(back["photo"], html)
        self.assertIn("/trade/card/%s/%s" % (self.key, back["id"]), html)
        self.assertIn("Overall grade (estimate)", html)
        html = self.client.get("/trade/card/%s/%s" % (self.key, back["id"])).get_data(as_text=True)
        self.assertIn("Back side", html)
        self.assertIn(back["photo"], html)
        self.assertIn("Overall grade (estimate)", html)

    def test_detail_photo_frame_supports_drag_to_move(self):
        front = self.cards["front"]
        html = self.client.get("/trade/card/%s/%s" % (self.key, front["id"])).get_data(as_text=True)
        self.assertIn('id="detail-photo-frame"', html)
        self.assertIn('draggable="false"', html)
        self.assertIn("then drag to move", html)
        self.assertIn("zoom-1", html)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "static", "trade.js"), encoding="utf-8") as fh:
            js = fh.read()
        for token in ("pointerdown", "pointermove", "setPointerCapture", "scrollLeft", "scrollTop",
                      "can-pan", "window.addEventListener(\"pointerup\", endDrag)", "window.addEventListener(\"blur\", endDrag)"):
            self.assertIn(token, js)
        with open(os.path.join(root, "static", "style.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn("cursor: grab", css)
        self.assertIn("cursor: grabbing", css)

    def test_merged_front_and_back_share_one_row_on_desktop(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "static", "style.css"), encoding="utf-8") as fh:
            css = fh.read()
        base = ".trade-sides { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr));"
        phone = "@media (max-width: 640px) {\n  .trade-sides { grid-template-columns: 1fr; }"
        self.assertIn(base, css)
        self.assertIn(".trade-side img { width: 100%; height: auto; display: block;", css)
        self.assertIn(phone, css)
        self.assertLess(css.index(base), css.index(phone))

    def test_listing_or_removing_one_side_lists_or_removes_the_other_side(self):
        front, back = self.cards["front"], self.cards["back"]
        accounts.set_for_sale("u1", front["id"], False)
        cards = {card["side"]: card for card in accounts.read("u1")}
        self.assertFalse(cards["front"]["for_sale"])
        self.assertFalse(cards["back"]["for_sale"])
        accounts.set_for_sale("u1", front["id"], True)
        cards = {card["side"]: card for card in accounts.read("u1")}
        self.assertTrue(cards["front"]["for_sale"])
        self.assertTrue(cards["back"]["for_sale"])
        html = self.client.get("/search").get_data(as_text=True)
        self.assertIn("Front side", html)
        self.assertIn("Back side", html)
        anon = web.app.test_client()
        detail = anon.get("/trade/card/%s/%s" % (self.key, front["id"])).get_data(as_text=True)
        self.assertIn("detail-other-photo", detail)
        self.assertIn(back["photo"], detail)

    def test_public_viewer_loses_the_card_when_it_is_taken_off_sale(self):
        front, back = self.cards["front"], self.cards["back"]
        anon = web.app.test_client()
        accounts.set_for_sale("u1", back["id"], False)
        res = anon.get("/trade/card/%s/%s" % (self.key, front["id"]))
        self.assertEqual(res.status_code, 404)
        accounts.set_for_sale("u1", back["id"], True)
        html = anon.get("/trade/card/%s/%s" % (self.key, front["id"])).get_data(as_text=True)
        self.assertIn("Front side", html)
        self.assertIn("Back side", html)
        self.assertIn("detail-other-photo", html)

    def test_overall_grades_say_estimate_on_the_card_page_and_in_the_report(self):
        answer = {"card": {"name": "Charizard", "number": "4", "year": "1999"},
                  "grades": [], "population": {"total": 0, "companies": {}},
                  "raw": {"sold": None, "asked": None}, "period": "90d"}
        with unittest.mock.patch.object(web.market, "market", return_value=answer):
            html = self.client.get("/card?number=4&grade=9.5").get_data(as_text=True)
        self.assertIn("This card (estimate)", html)
        combined = {"grade": 9.5, "subgrades": {
            "centering": 9.5, "corners": 9.5, "edges": 9.5, "surface": 9.5}}
        lines = scales.build_summary({"sides": {}}, combined, "bgs", "Pokémon")
        self.assertIn("CARD (Pokémon) 9.5 (estimate)", "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
