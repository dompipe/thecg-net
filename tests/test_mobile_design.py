"""Mobile design pass: larger text, stacked forms and full-width buttons."""

from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
        return handle.read()


class MobileDesignTest(unittest.TestCase):
    def test_mobile_css_is_loaded_last_on_public_pages(self):
        for name in (
            "wanted.html", "landing.html", "search.html", "trade.html",
            "card.html", "card_detail.html", "shopify.html", "forms.html",
            "join.html", "signin.html", "pay.html", "alerts.html",
            "dashboard.html", "list.html", "slab_lookup.html", "guide.html",
        ):
            html = read(os.path.join("templates", name))
            links = re.findall(r"<link[^>]+stylesheet[^>]*>", html)
            self.assertTrue(links, name)
            self.assertIn("mobile.css", links[-1], name)
            self.assertIn("?v={{ build }}", links[-1], name)

    def test_mobile_css_has_no_rules_outside_the_small_screen_query(self):
        css = read(os.path.join("static", "mobile.css"))
        self.assertTrue(css.lstrip().startswith("/*"))
        query = "@media (max-width: 1024px), (hover: none) and (pointer: coarse) {"
        self.assertIn(query, css)
        # Nothing but comments/whitespace may sit before the single media query.
        before = css[:css.index(query)]
        before = re.sub(r"/\*.*?\*/", "", before, flags=re.S)
        self.assertEqual(before.strip(), "")
        self.assertEqual(css.count("@media"), 1)
        # The closing brace is the last non-space character.
        self.assertTrue(css.rstrip().endswith("}"))

    def test_mobile_text_form_and_button_sizes(self):
        css = read(os.path.join("static", "mobile.css"))
        for needle in (
            "font-size: 24px;",
            "min-height: 68px;",
            ".btn.btn-sm",
            "grid-template-columns: 1fr;",
            "width: 100%;",
            ".wanted-row",
            ".wanted-side",
            ".wanted-custom-form",
            ".wanted-search",
            ".site-nav-links",
            "font-size: 48px;",
            ".wanted-load-more",
        ):
            self.assertIn(needle, css, needle)
        self.assertIn(".wanted-load-more", css)
        # Public buttons and fields are built big for a finger and for reading.
        public_block = css[:css.index("/* ---------- grader page ---------- */")]
        for needle in (
            "min-height: 64px;",
            "min-height: 56px;",
            "font-size: 22.5px;",
            "font-size: 24px;",
        ):
            self.assertIn(needle, public_block, needle)

    def test_grader_page_mobile_controls_are_larger(self):
        css = read(os.path.join("static", "mobile.css"))
        for needle in (
            "body.grader-page .topbar .btn",
            "body.grader-page .toolbar-workflow",
            "body.grader-page .mobile-bar .mtab",
            "body.grader-page .stagebar",
            "body.grader-page .seg",
            "body.grader-page .card h3",
            "body.grader-page .slab-num",
            "body.grader-page .subgrid",
            "body.grader-page .qcell",
            "body.grader-page .erow",
            "body.grader-page .perim-input",
            "body.grader-page .modal-actions",
        ):
            self.assertIn(needle, css, needle)
        grader_rules = css[css.index("/* ---------- grader page ---------- */"):]
        self.assertNotIn("@media", grader_rules)
        for size in ("font-size: 16px;", "min-height: 46px;", "min-height: 44px;"):
            self.assertIn(size, grader_rules, size)

    def test_grader_elephant_mobile_sizes(self):
        css = read(os.path.join("static", "mobile.css"))
        marker = "/* ---------- grader page: elephant mobile ---------- */"
        self.assertIn(marker, css)
        self.assertEqual(css.count("@media"), 1)
        block = css[css.index(marker):]
        self.assertNotIn("@media", block)
        for needle in (
            "body.grader-page .topbar .icon-btn",
            "min-height: 56px;",
            "body.grader-page .empty h2",
            "font-size: 30px;",
            "body.grader-page .slab-num",
            "font-size: 58px;",
            "body.grader-page .subcell .v",
            "font-size: 32px;",
            "body.grader-page .erow",
            "min-height: 64px;",
            "body.grader-page .qcell",
            "min-height: 78px;",
            "grid-template-rows: minmax(500px, 66vh) auto;",
        ):
            self.assertIn(needle, block, needle)
        self.assertIn("font-size: 17px;", block)
        self.assertIn("body.grader-page .nudge-row > .nudge-label", css)
        # Old button sizes are gone; the final button rule is the only source.
        for old in (
            "min-height: 62px;",
            "min-height: 58px;",
            "body.grader-page #btn-card {\n    min-height:",
            "body.grader-page .panel .btn {\n    min-height:",
            "body.grader-page .mobile-bar .mobile-save {",
        ):
            self.assertNotIn(old, css, old)

    def test_grader_template_loads_mobile_css_last(self):
        html = read(os.path.join("templates", "index.html"))
        links = re.findall(r"<link[^>]+stylesheet[^>]*>", html)
        self.assertTrue(links)
        self.assertIn("mobile.css", links[-1])

    def test_grader_is_huge_with_moderate_text(self):
        css = read(os.path.join("static", "mobile.css"))
        marker = "/* Standard action buttons on the phone grader: heavy grid, full width. */"
        self.assertIn(marker, css)
        block = css[css.index(marker):]
        self.assertNotIn("@media", block)
        for needle in (
            "body.grader-page .topbar .btn",
            "body.grader-page #btn-camera",
            "body.grader-page #btn-card",
            "body.grader-page .empty-actions .btn",
            "body.grader-page .slab-actions .btn",
            "body.grader-page .panel .btn",
            "body.grader-page .modal .btn",
            "width: 100%;",
            "max-width: 100%;",
            "height: auto;",
            "min-height: 144px;",
            "max-height: none;",
            "font-size: clamp(28px, 9.6vw, 44px);",
            "font-weight: 600;",
            "flex-direction: column;",
            "display: grid;",
            "grid-template-columns: repeat(2, minmax(0, 1fr));",
        ):
            self.assertIn(needle, block, needle)
        self.assertNotIn("width: 125px;", css)
        self.assertNotIn("120px tall", css)
        self.assertNotIn("height: 60px;\n    min-height: 60px;", css)
        huge = "/* ---------- phone grader: 4x controls and 2.5x text ---------- */"
        self.assertIn(huge, css)
        huge_block = css[css.index(huge):]
        self.assertNotIn("@media", huge_block)
        for needle in (
            "font-size: 40px;",
            "body.grader-page .empty h2",
            "font-size: 55px;",
            "body.grader-page .stagebar",
            "body.grader-page .zoomgroup",
            "body.grader-page .jumpgroup",
            "min-height: 96px;",
            "body.grader-page .review-star",
            "min-height: 92px;",
        ):
            self.assertIn(needle, huge_block, needle)

    def test_one_size_class_scales_all_phone_pages(self):
        css = read(os.path.join("static", "mobile.css"))
        self.assertIn("html.ui-scale button,", css)
        self.assertIn("html.ui-scale .btn,", css)
        self.assertIn("scale: 0.001;", css)
        self.assertIn("html.ui-scale .site-nav .btn,", css)
        self.assertIn("scale: 1;", css)
        self.assertIn("html.ui-scale .landing-grid {", css)
        self.assertIn("html.ui-scale .landing-card img {", css)
        self.assertIn("html.ui-scale .shop-gallery-stage {", css)
        self.assertIn("html.ui-scale #shop-card-grid {", css)
        self.assertIn("html.ui-scale .detail-photo-frame,", css)
        self.assertIn("html.ui-scale img,", css)
        self.assertIn("scale: 0.5;", css)
        self.assertNotIn("zoom: 0.75;", css)
        for path in os.listdir(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")):
            if not path.endswith(".html"):
                continue
            html = read(os.path.join("templates", path))
            if "<html" not in html:
                continue
            self.assertRegex(html, r'<html[^>]*class="[^"]*ui-scale', path)
            links = re.findall(r'<link[^>]+stylesheet[^>]*>', html)
            self.assertTrue(links and "mobile.css" in links[-1], path)

    def test_wanted_page_gets_the_mobile_stylesheet(self):
        import app as web

        client = web.app.test_client()
        res = client.get("/wanted")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("mobile.css", html)
        self.assertLess(html.index("makeover.css"), html.index("mobile.css"))
        res.close()


if __name__ == "__main__":
    unittest.main()
