"""Home page performance and security header checks."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402


class SeoPerformanceTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.client = web.app.test_client()

    def test_home_uses_one_preloaded_css_bundle_with_critical_css(self):
        res = self.client.get("/")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("<style>", html)
        self.assertIn(".landing-hero", html.split("</style>", 1)[0])
        self.assertIn('rel="preload" href="/assets/landing.css?v=', html)
        self.assertIn('as="style"', html)
        self.assertIn("onload=\"this.rel='stylesheet'\"", html)
        self.assertNotIn("fonts.googleapis.com", html)
        self.assertNotIn('href="/static/contemporary.css', html)
        self.assertEqual(html.count('rel="preload" href="/assets/landing.css'), 1)
        # All images in the home template declare their space.
        template = open(os.path.join(os.path.dirname(os.path.dirname(
            os.path.abspath(__file__))), "templates", "landing.html"),
            encoding="utf-8").read()
        for tag in re.findall(r"<img\b[^>]*>", template):
            self.assertIn("width=", tag)
            self.assertIn("height=", tag)
        res.close()

    def test_landing_bundle_contains_all_six_stylesheets(self):
        bundle = self.client.get("/assets/landing.css")
        self.assertEqual(bundle.status_code, 200)
        self.assertEqual(bundle.mimetype, "text/css")
        css = bundle.get_data(as_text=True)
        self.assertIn("font-family: 'Inter'", css)
        self.assertIn(".site-nav", css)
        self.assertIn(".landing-hero", css)
        self.assertIn(".landing-card-media", css)
        self.assertIn("@media (max-width: 1024px)", css)
        self.assertIn("html.ui-scale .landing-grid", css)
        self.assertIn(".cg-scroll-rail-fill", css)
        self.assertNotIn("fonts.googleapis.com", css)
        self.assertNotIn("/*", css)
        cache = bundle.headers.get("Cache-Control", "")
        self.assertIn("public", cache)
        self.assertIn("max-age=604800", cache)
        self.assertIn("s-maxage=604800", cache)
        self.assertIn("stale-while-revalidate=86400", cache)
        bundle.close()

    def test_security_headers_and_private_page_cache(self):
        res = self.client.get("/")
        self.assertEqual(res.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(res.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")
        self.assertIn("max-age=63072000", res.headers.get("Strict-Transport-Security", ""))
        policy = res.headers.get("Content-Security-Policy-Report-Only", "")
        self.assertIn("default-src 'self'", policy)
        self.assertIn("https://cdn.jsdelivr.net", policy)
        self.assertIn("report-uri /csp-report/", policy)
        self.assertIn("no-store", res.headers.get("Cache-Control", ""))
        res.close()
        report = self.client.post("/csp-report/", data="{}", content_type="application/csp-report")
        self.assertEqual(report.status_code, 204)
        report.close()

    def test_static_css_uses_public_cache(self):
        res = self.client.get("/static/style.css")
        self.assertEqual(res.status_code, 200)
        cache = res.headers.get("Cache-Control", "")
        self.assertIn("public", cache)
        self.assertIn("max-age=604800", cache)
        self.assertIn("s-maxage=604800", cache)
        self.assertIn("stale-while-revalidate=86400", cache)
        self.assertEqual(res.headers.get("Vary"), "Accept-Encoding")
        self.assertEqual(res.headers.get("X-Frame-Options"), "SAMEORIGIN")
        res.close()

    def test_other_pages_still_load_contemporary_css(self):
        html = self.client.get("/guide").get_data(as_text=True)
        self.assertIn("contemporary.css", html)


if __name__ == "__main__":
    unittest.main()
