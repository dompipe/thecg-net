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
            if name == "landing.html":
                # The home page loads one preloaded bundle whose source order ends
                # with mobile.css before contemporary.css.
                self.assertIn("/assets/landing.css?v={{ build }}", html, name)
                self.assertIn('rel="preload"', html, name)
                self.assertIn('as="style"', html, name)
                self.assertIn("onload=\"this.rel='stylesheet'\"", html, name)
                continue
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
            "body.grader-page .topbar.grader-tools .icon-btn",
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
            "body.grader-page .modal {",
        ):
            self.assertIn(needle, css, needle)
        grader_rules = css[css.index("/* ---------- grader page ---------- */"):]
        self.assertNotIn("@media", grader_rules)
        for size in ("font-size: 16px;", "min-height: 46px;", "min-height: 44px;"):
            self.assertIn(size, grader_rules, size)

    def test_grader_mobile_uses_normal_page_layout_and_roomy_canvas(self):
        css = read(os.path.join("static", "mobile.css"))
        marker = "/* ---------- grader page: standard page layout on phones ---------- */"
        self.assertIn(marker, css)
        self.assertEqual(css.count("@media"), 1)
        block = css[css.index(marker):]
        self.assertNotIn("@media", block)
        for needle in (
            "html.ui-scale body.grader-page button,",
            "html.ui-scale body.grader-page .btn,",
            "html.ui-scale body.grader-page canvas#stage,",
            "scale: 1;",
            "body.grader-page .grader-shell",
            "body.grader-page .grader-hero",
            "body.grader-page .grader-hero .hero-actions",
            "grid-template-columns: repeat(2, minmax(0, 1fr));",
            "min-height: 56px;",
            "font-size: 18px;",
            "body.grader-page .topbar.grader-tools",
            "body.grader-page .grader-main",
            "grid-template-columns: 1fr;",
            "height: clamp(360px, 58vh, 560px);",
            "min-height: 360px;",
        ):
            self.assertIn(needle, block, needle)
        # The old huge grader styles that crushed the canvas are gone.
        for old in (
            "elephant mobile",
            "4x controls",
            "Standard action buttons on the phone grader",
            "min-height: 144px;",
            "font-size: 40px;",
            "grid-template-rows: minmax(500px, 66vh) auto;",
        ):
            self.assertNotIn(old, css, old)
        self.assertNotIn("width: 125px;", css)

    def test_grader_template_is_a_normal_page_with_buttons(self):
        html = read(os.path.join("templates", "index.html"))
        for needle in (
            '<body class="grader-page">',
            'class="grader-shell page-shell"',
            'class="page-hero grader-hero"',
            'class="hero-actions toolbar toolbar-workflow"',
            '<header class="topbar grader-tools"',
            '<main class="grader-main">',
            'id="btn-camera"',
            'id="btn-outline"',
            'id="btn-clear"',
            'id="btn-card"',
            'id="stage"',
            'id="panel"',
            'id="file"',
        ):
            self.assertIn(needle, html, needle)
        self.assertNotIn('<header class="topbar">', html)
        self.assertEqual(html.count('id="btn-camera"'), 1)

    def test_grader_template_loads_mobile_css_last(self):
        html = read(os.path.join("templates", "index.html"))
        links = re.findall(r"<link[^>]+stylesheet[^>]*>", html)
        self.assertTrue(links)
        self.assertIn("mobile.css", links[-1])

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
            if path == "landing.html":
                self.assertIn("/assets/landing.css?v={{ build }}", html, path)
                continue
            links = re.findall(r'<link[^>]+stylesheet[^>]*>', html)
            self.assertTrue(links and "mobile.css" in links[-1], path)

    def test_search_page_buttons_stay_visible_on_phone(self):
        css = read(os.path.join("static", "mobile.css"))
        self.assertIn(
            "html.ui-scale .search-main button,\n"
            "  html.ui-scale .search-main .btn,\n"
            "  html.ui-scale .shop-main button,\n"
            "  html.ui-scale .shop-main .btn {\n"
            "    scale: 1;\n"
            "  }",
            css,
        )
        html = read(os.path.join("templates", "search.html"))
        self.assertIn('<button class="btn primary" type="submit">Search</button>', html)
        self.assertIn('class="daily-main search-main"', html)

    def test_all_form_buttons_stay_visible_on_phone(self):
        css = read(os.path.join("static", "mobile.css"))
        self.assertIn(
            "html.ui-scale form button,\n"
            "  html.ui-scale form .btn,\n"
            "  html.ui-scale form input[type=\"submit\"],\n"
            "  html.ui-scale form input[type=\"button\"] {\n"
            "    scale: 1;\n"
            "  }",
            css,
        )

    def test_every_form_has_a_labelled_submit_button(self):
        templates = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")
        for name in sorted(os.listdir(templates)):
            if not name.endswith(".html"):
                continue
            html = read(os.path.join(templates, name))
            for form in re.findall(r"<form\b.*?</form>", html, re.S):
                match = re.search(r'<button\b[^>]*type="submit"[^>]*>(.*?)</button>', form, re.S)
                self.assertIsNotNone(match, name)
                label = re.sub(r"<[^>]+>", " ", match.group(1))
                label = re.sub(r"\s+", " ", label).strip()
                self.assertTrue(label, name)

    def test_cart_drawer_buttons_stay_visible_on_phone(self):
        css = read(os.path.join("static", "mobile.css"))
        self.assertIn(
            "html.ui-scale .shop-cart-drawer button,\n"
            "  html.ui-scale .shop-cart-drawer .btn {\n"
            "    scale: 1;\n"
            "  }",
            css,
        )
        html = read(os.path.join("templates", "_shop_cart.html"))
        self.assertIn('class="shop-cart-drawer"', html)
        script = read(os.path.join("static", "shop.js"))
        self.assertIn('remove.textContent = "Remove";', script)
        self.assertIn('remove.setAttribute("data-cart-remove", entry.cart_id);', script)

    def test_card_detail_buttons_stay_visible_on_phone(self):
        css = read(os.path.join("static", "mobile.css"))
        self.assertIn(
            "html.ui-scale .card-detail-page button,\n"
            "  html.ui-scale .card-detail-page .btn {\n"
            "    scale: 1;\n"
            "  }",
            css,
        )
        html = read(os.path.join("templates", "card_detail.html"))
        self.assertIn('<body class="daily-page card-detail-page">', html)
        self.assertIn("Check this card in the grader", html)

    def test_my_list_buttons_stay_visible_on_phone(self):
        css = read(os.path.join("static", "mobile.css"))
        self.assertIn(
            "html.ui-scale .list-page button,\n"
            "  html.ui-scale .list-page .btn,\n"
            "  html.ui-scale .list-page .ebay-copy {\n"
            "    scale: 1;\n"
            "  }",
            css,
        )
        html = read(os.path.join("templates", "list.html"))
        self.assertIn('<body class="daily-page list-page">', html)
        card = read(os.path.join("templates", "_card.html"))
        self.assertIn('<button class="btn btn-sm" type="submit">Save details</button>', card)

    def test_store_search_and_card_page_have_full_details_buttons(self):
        store = read(os.path.join("templates", "shopify.html"))
        self.assertIn('class="btn btn-sm" href="{{ item.detail_url }}">View card</a>', store)
        self.assertIn('class="btn subtle btn-sm" href="{{ item.card_url }}">Full details</a>', store)
        card = read(os.path.join("templates", "shopify_card.html"))
        self.assertIn('class="btn subtle" href="{{ item.card_url }}">Full details</a>', card)
        self.assertIn('class="daily-main shop-main shop-card-main"', card)

    def test_wanted_page_gets_the_mobile_stylesheet(self):
        import app as web

        client = web.app.test_client()
        res = client.get("/wanted")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("mobile.css", html)
        self.assertLess(html.index("makeover.css"), html.index("mobile.css"))
        self.assertIn('class="daily-main page-shell wanted-main"', html)
        css = read(os.path.join("static", "mobile.css"))
        self.assertIn(
            "html.ui-scale .wanted-main button,\n"
            "  html.ui-scale .wanted-main .btn {\n"
            "    scale: 1;\n"
            "  }",
            css,
        )
        res.close()


if __name__ == "__main__":
    unittest.main()
