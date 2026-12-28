"""Tests for buyer protection, dashboard, guide, analytics and shared navigation."""

import json
import os
import sys
import tempfile
import unittest
import unittest.mock
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import accounts, agreements, analytics, presence, profiles, sellers, usage  # noqa: E402


class MakeoverTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.alice = {"id": "alice-id", "email": "alice@example.com", "name": "Alice",
                      "picture": "https://example.com/a.png"}
        self.bob = {"id": "bob-id", "email": "bob@example.com", "name": "Bob",
                    "picture": "https://example.com/b.png"}
        profiles.save_profile(self.alice)
        profiles.save_profile(self.bob)
        self.alice_key = profiles.key(self.alice["id"])
        self.bob_key = profiles.key(self.bob["id"])

    def client_for(self, user=None):
        client = web.app.test_client()
        if user:
            with client.session_transaction() as sess:
                sess["user"] = user
                sess["agreed"] = agreements.JOIN_VERSION
        return client

    def add_card(self, user, name="Makeover Card", *, for_sale=False, price=42.0):
        payload = {
            "game": "pokemon", "set": "Base Set", "number": "4/102", "name": name,
            "year": "1999", "scale": "bgs", "grade": 9.0, "side": "front",
            "subgrades": {"centering": 9.5, "corners": 9.0, "edges": 9.0, "surface": 9.0},
            "photo": "", "price": price, "breakdown": {},
        }
        accounts.add(user["id"], dict(payload, side="back"), side="back")
        front = accounts.add(user["id"], payload, side="front")[0]
        if for_sale:
            accounts.set_for_sale(user["id"], front["id"], True)
        return next(row for row in accounts.read(user["id"]) if row["id"] == front["id"])

    # ---- buyer protection ----

    def test_buyer_protection_page_and_links(self):
        anon = self.client_for()
        res = anon.get("/buyer-protection")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        html = res.get_data(as_text=True)
        plain = " ".join(html.split())
        for text in ("Buyer protection with PayPal", "Purchase Protection is a PayPal policy, not a switch on",
                     "Resolution Center", "180 days", "30 days from delivery or 180 days from payment",
                     "Friends and Family", "PayPal decides each claim",
                     "https://www.paypal.com/en/legalhub/paypal/buyer-protection",
                     "not exact", "site-footer", "site-nav"):
            self.assertIn(text, plain if " " in text else html)
        with unittest.mock.patch.dict(os.environ,
                                      {"PAYPAL_BUYER_PROTECTION_URL": "https://example.test/bp"}):
            html = anon.get("/buyer-protection").get_data(as_text=True)
        self.assertIn("https://example.test/bp", html)

        card = self.add_card(self.alice, "Protected Card", for_sale=True)
        detail = anon.get("/trade/card/%s/%s" % (self.alice_key, card["id"])).get_data(as_text=True)
        self.assertIn("/buyer-protection", detail)
        self.assertIn("PayPal Purchase Protection", detail)
        terms = anon.get("/terms").get_data(as_text=True)
        self.assertIn("/buyer-protection", terms)
        self.assertIn("Purchase Protection", terms)
        seller = anon.get("/seller-protection").get_data(as_text=True)
        self.assertIn("/buyer-protection", seller)
        footer = anon.get("/search").get_data(as_text=True)
        self.assertIn("Buyer protection", footer)
        self.assertIn("/guide", footer)
        self.assertIn("/analytics", footer)
        self.assertIn("/dashboard", footer)

    # ---- aggregate analytics ----

    def test_analytics_records_only_aggregate_counts(self):
        day = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        analytics.record_page("/search?q=secretword&email=alice@example.com", now=day)
        analytics.record_page("/search", now=day)
        analytics.record_page("/trade/card/" + self.alice_key + "/card123", now=day)
        analytics.record_page("/static/style.css", now=day)
        analytics.record_page("/api/health", now=day)
        analytics.record_page("/auth/google/callback", now=day)
        analytics.record_page("/paypal/return?token=ORDER123", now=day)
        analytics.record_page("/my-photo/photo.png", now=day)
        analytics.record_page("/favicon.ico", now=day)
        analytics.record_page("/analytics?days=7", now=day)
        analytics.record_page("/users", now=day)
        analytics.record_event("search", now=day)
        analytics.record_event("card_view", now=day)
        analytics.record_event("not valid event!", now=day)
        data = analytics.summary(7, now=day)
        self.assertEqual(data["total_views"], 3)
        self.assertEqual(data["total_events"], 2)
        self.assertEqual(data["top_pages"][0], {"path": "/search", "views": 2, "share": 66.7})
        self.assertEqual(data["top_pages"][1]["path"], "/trade/card (card detail)")
        self.assertEqual(data["events"], [
            {"name": "card_view", "count": 1}, {"name": "search", "count": 1}])
        rows = {row["date"]: row for row in data["daily"]}
        self.assertEqual(rows["2026-12-10"]["views"], 3)
        self.assertEqual(rows["2026-12-10"]["events"], 2)
        self.assertEqual(rows["2026-12-10"]["bar"], 100.0)
        self.assertEqual(rows["2026-12-09"]["views"], 0)
        raw = "".join(path.read_text(encoding="utf-8")
                      for path in (analytics.folder()).glob("*.json"))
        for secret in ("secretword", "alice@example.com", "ORDER123", "card123", "127.0.0.1"):
            self.assertNotIn(secret, raw)
        self.assertEqual(len(list((analytics.folder()).glob("*.json"))), 1)

    def test_top_pages_add_up_to_the_period_total(self):
        day = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
        for n in range(15):
            analytics.record_page("/page-%d" % n, now=day)
        data = analytics.summary(7, now=day)
        self.assertEqual(data["total_views"], 15)
        rows = data["top_pages"]
        self.assertEqual(len(rows), 13)
        self.assertEqual(sum(row["views"] for row in rows), data["total_views"])
        self.assertEqual(round(sum(row["share"] for row in rows), 1), 100.0)
        self.assertEqual(rows[-1], {"path": "All other pages", "views": 3,
                                   "share": 20.0, "other": True})
        html = self.client_for().get("/analytics").get_data(as_text=True)
        self.assertIn("All other pages", html)
        self.assertIn("so the views add up to the period total", html)

    def test_owner_page_views_are_not_counted(self):
        owner = {"id": "owner-google-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_file = analytics.folder() / (today + ".json")
        owner_client = self.client_for(owner)
        self.assertEqual(owner_client.get("/guide").status_code, 200)
        saved = json.loads(day_file.read_text(encoding="utf-8")) if day_file.exists() else {}
        self.assertEqual(saved.get("pages", {}).get("/guide", 0), 0)
        pending_owner = self.client_for()
        with pending_owner.session_transaction() as sess:
            sess["pending_user"] = owner
        self.assertEqual(pending_owner.get("/join").status_code, 200)
        saved = json.loads(day_file.read_text(encoding="utf-8")) if day_file.exists() else {}
        self.assertEqual(saved.get("pages", {}).get("/join", 0), 0)
        anon = self.client_for()
        self.assertEqual(anon.get("/guide").status_code, 200)
        saved = json.loads(day_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["pages"].get("/guide"), 1)
        self.assertNotIn("/join", saved["pages"])

    def test_owner_browser_stays_private_after_sign_out(self):
        owner = {"id": "owner-google-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        owner_client = self.client_for(owner)
        self.assertEqual(owner_client.get("/guide").status_code, 200)
        cookie = owner_client.get_cookie(web.OWNER_PRIVATE_COOKIE)
        self.assertIsNotNone(cookie)
        # A fresh visitor client with the owner browser cookie and no sign-in.
        fresh = self.client_for()
        fresh.set_cookie(web.OWNER_PRIVATE_COOKIE, cookie.value)
        before = presence.summary()["concurrent"]
        self.assertEqual(fresh.get("/guide").status_code, 200)
        self.assertEqual(fresh.get("/search?q=charizard").status_code, 200)
        self.assertEqual(presence.summary()["concurrent"], before)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_file = analytics.folder() / (today + ".json")
        saved = json.loads(day_file.read_text(encoding="utf-8")) if day_file.exists() else {}
        self.assertEqual(saved.get("pages", {}).get("/guide", 0), 0)
        self.assertEqual(saved.get("events", {}).get("search", 0), 0)

    def test_simple_page_refresh_is_not_counted_twice(self):
        anon = self.client_for()
        self.assertEqual(anon.get("/guide").status_code, 200)
        self.assertEqual(anon.get("/guide").status_code, 200)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_file = analytics.folder() / (today + ".json")
        saved = json.loads(day_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["pages"].get("/guide"), 1)
        self.assertEqual(anon.get("/search?q=charizard").status_code, 200)
        saved = json.loads(day_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["pages"].get("/search"), 1)
        self.assertEqual(anon.get("/guide").status_code, 200)
        saved = json.loads(day_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["pages"].get("/guide"), 2)

    def test_assets_and_missing_paths_are_not_page_views(self):
        anon = self.client_for()
        for path in ("/manifest.webmanifest", "/robots.txt", "/sitemap.xml",
                     "/sw.js", "/cgstore/img/abc.webp", "/not-a-real-page"):
            anon.get(path)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_file = analytics.folder() / (today + ".json")
        saved = json.loads(day_file.read_text(encoding="utf-8")) if day_file.exists() else {}
        self.assertEqual(saved.get("pages", {}), {})
        self.assertEqual(presence.summary()["concurrent"], 0)

    def test_marked_owner_account_is_not_counted(self):
        passkey = {"id": "owner-passkey-id", "name": "User", "passkey": True}
        profiles.save_profile(passkey)
        target = profiles.path(passkey["id"])
        data = json.loads(target.read_text(encoding="utf-8"))
        data["owner_private"] = True
        target.write_text(json.dumps(data), encoding="utf-8")
        client = self.client_for(passkey)
        self.assertEqual(client.get("/guide").status_code, 200)
        self.assertEqual(client.get("/search?q=charizard").status_code, 200)
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_file = analytics.folder() / (today + ".json")
        saved = json.loads(day_file.read_text(encoding="utf-8")) if day_file.exists() else {}
        self.assertEqual(saved.get("pages", {}).get("/guide", 0), 0)
        events = {row["name"]: row["count"] for row in analytics.summary(1)["events"]}
        self.assertEqual(events.get("search", 0), 0)
        self.assertEqual(presence.summary()["concurrent"], 0)
        self.assertTrue(json.loads(target.read_text(encoding="utf-8")).get("owner_private"))

    def test_owner_actions_and_live_visits_are_not_counted(self):
        owner = {"id": "owner-google-id", "email": "baboonxiv@gmail.com", "name": "Owner"}
        profiles.save_profile(owner)
        owner_client = self.client_for(owner)
        before = presence.summary()["concurrent"]
        self.assertEqual(owner_client.get("/guide").status_code, 200)
        self.assertEqual(owner_client.get("/search?q=charizard").status_code, 200)
        res = owner_client.post("/api/list", json={"card": {"name": "Owner card", "grade": 9.0,
                                                           "scale": "bgs"}})
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        self.assertEqual(presence.summary()["concurrent"], before)
        events = {row["name"]: row["count"] for row in analytics.summary(1)["events"]}
        self.assertEqual(events.get("search", 0), 0)
        self.assertEqual(events.get("card_saved", 0), 0)

    def test_analytics_page_and_request_counting(self):
        anon = self.client_for()
        res = anon.get("/analytics?days=7")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        html = res.get_data(as_text=True)
        for text in ("Site analytics", "Traffic overview", "Page views today", "Top pages",
                     "Site actions", "No IP addresses, no cookies", "About these counts",
                     "not exact", "site-nav"):
            self.assertIn(text, html)
        for text in ("What is counted", "data/analytics", "JSON", "First-party",
                     "card_listed", "GET page requests"):
            self.assertNotIn(text, html)
        res = anon.get("/users")
        self.assertEqual(res.status_code, 200, res.get_data(as_text=True))
        # Refreshing the count pages adds no page view and no live visit.
        self.assertEqual(presence.summary()["concurrent"], 0)
        analytics.record_page("/guide")
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        day_file = analytics.folder() / (today + ".json")
        saved = json.loads(day_file.read_text(encoding="utf-8"))
        self.assertNotIn("/analytics", saved["pages"])
        self.assertNotIn("/users", saved["pages"])
        self.assertGreaterEqual(saved["pages"].get("/guide", 0), 1)
        self.assertNotIn("127.0.0.1", day_file.read_text(encoding="utf-8"))
        # Invalid day values fall back to 30 days.
        self.assertEqual(anon.get("/analytics?days=bad").status_code, 200)
        self.assertEqual(anon.get("/analytics?days=999").status_code, 200)
        summary = analytics.summary(30)
        self.assertEqual(summary["days"], 30)
        self.assertIn("events", summary)

    def test_action_events_are_recorded_for_search_card_view_and_slab_lookup(self):
        self.add_card(self.alice, "Counted Card", for_sale=True)
        anon = self.client_for()
        anon.get("/search?q=Counted&game=pokemon")
        html = anon.get("/trade").get_data(as_text=True)
        card_id = accounts.read(self.alice["id"])[0]["id"]
        anon.get("/trade/card/%s/%s" % (self.alice_key, card_id))
        with unittest.mock.patch.object(web.slabs, "_get_json",
                                        return_value={"IsValidRequest": False, "PSACert": {}}), \
                unittest.mock.patch.dict(os.environ, {"PSA_API_TOKEN": "test-token"}):
            anon.get("/api/slab-lookup?grader=PSA&cert=99999999")
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        events = json.loads((analytics.folder() / (today + ".json")).read_text(encoding="utf-8"))["events"]
        for name in ("search", "card_view", "slab_lookup", "slab_lookup_not_found"):
            self.assertGreaterEqual(events.get(name, 0), 1, name)
        raw = (analytics.folder() / (today + ".json")).read_text(encoding="utf-8")
        self.assertNotIn("Counted", raw)
        self.assertNotIn("99999999", raw)
        self.assertNotIn("test-token", raw)
        self.assertIsNotNone(html)

    # ---- guide, dashboard, paid seller grading and navigation ----

    def test_guide_page_explains_the_site_and_grading_price(self):
        html = self.client_for().get("/guide").get_data(as_text=True)
        plain = " ".join(html.split())
        for text in ("How to use TCG Card Grader", "4 free cards each day",
                     "$10 gives you 30 days of unlimited grading and selling",
                     "$10 month pass", "gives you 30 days of unlimited grading and selling",
                     "A live counter in the top bar shows the cards left today",
                     "Each new photo you grade uses one free card",
                     "If you send the same photo again, it does not use another free card",
                     "No tokens. For $10 you get unlimited cards every day, for 30 days.",
                     "PayPal Purchase Protection"):
            self.assertIn(text, plain, text)
        for text in ("not exact", "site-footer", "site-nav"):
            self.assertIn(text, html, text)

    def test_dashboard_requires_sign_in_and_shows_account_overview(self):
        anon = self.client_for()
        res = anon.get("/dashboard")
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res.headers["Location"], "/login")
        self.add_card(self.alice, "Dashboard Card", for_sale=True, price=99.5)
        alice = self.client_for(self.alice)
        html = alice.get("/dashboard").get_data(as_text=True)
        for text in ("Welcome back, Alice", "Dashboard Card", "Saved cards", "For sale now",
                     "Your account", "Seller account", "Free cards today", "Saved search settings",
                     "Your recent cards", "Your recent sales", "Your recent purchases",
                     "Not active", "4 free cards each day",
                     "$10 gives you 30 days of unlimited grading and selling", "Get 30 days for $10",
                     "No tokens. For $10 you get unlimited cards every day, for 30 days.",
                     "site-footer"):
            self.assertIn(text, html)
        sellers.mark_paid_key(self.alice_key, "PAIDORDER")
        html = alice.get("/dashboard").get_data(as_text=True)
        self.assertIn("Paid ·", html)
        self.assertIn("Unlimited grading", html)
        self.assertIn("Included with your paid month", html)
        self.assertIn("grading is included for", html)
        # The seller fee stays paid and listing reports fee_due false.
        card = accounts.read(self.alice["id"])[0]
        res = alice.post("/api/sell/%s" % card["id"], json={"for_sale": True})
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.get_json()["fee_due"])
        self.assertTrue(res.get_json()["seller"]["paid"])
        html = alice.get("/trade").get_data(as_text=True)
        self.assertIn("grading is included", html)
        # Sign out only drops the session, not the account.
        self.assertEqual(alice.get("/logout").status_code, 302)
        self.assertEqual(alice.get("/dashboard").status_code, 302)

    def test_dashboard_shows_active_month_pass(self):
        usage.credit_pass(self.alice)
        html = self.client_for(self.alice).get("/dashboard").get_data(as_text=True)
        self.assertIn("Unlimited grading with your month pass", html)
        self.assertIn("month pass is active until", html)
        self.assertIn("Month pass ·", html)
        self.assertIn("Active · until", html)
        self.assertIn("Grading and selling are unlocked with your month pass", html)

    def test_shared_nav_and_footer_on_all_pages(self):
        self.add_card(self.alice, "Nav Card", for_sale=True, price=10.0)
        anon = self.client_for()
        alice = self.client_for(self.alice)
        public_pages = ["/", "/search", "/trade", "/slab-lookup", "/buyer-protection",
                        "/seller-protection", "/guide", "/analytics", "/privacy", "/terms",
                        "/login", "/join", "/card", "/pay"]
        for path in public_pages:
            res = anon.get(path)
            self.assertEqual(res.status_code, 200, path)
            html = res.get_data(as_text=True)
            for marker in ("site-nav", "site-footer", "not exact", "makeover.css",
                           'href="/search"', 'href="/trade"', "/buyer-protection",
                           "/guide", "/analytics", "/dashboard",
                           "site-footer-brand", "<b>TCG CARD</b><em>GRADER</em>",
                           "Clear photo grades, a bright card search, and a friendly place to trade cards.",
                           "three-ui.js"):
                self.assertIn(marker, html, "%s missing %s" % (path, marker))
        for path in ("/dashboard", "/list", "/trade"):
            res = alice.get(path)
            self.assertEqual(res.status_code, 200, path)
            html = res.get_data(as_text=True)
            self.assertIn("site-nav", html, path)
            self.assertIn("Sign out", html, path)
            self.assertIn("site-footer", html, path)
            self.assertIn("site-footer-brand", html, path)
            self.assertIn("Clear photo grades, a bright card search, and a friendly place to trade cards.", html, path)
        # Anonymous nav shows Sign in and Join; signed-in nav shows account links.
        anon_guide = anon.get("/guide").get_data(as_text=True)
        self.assertIn("Sign in", anon_guide)
        self.assertIn('href="/login"', anon_guide)
        self.assertIn('href="/join"', anon_guide)
        self.assertIn(">Join</a>", anon_guide)
        self.assertIn("4 FREE GRADINGS A DAY FOR JOINING!", anon_guide)
        self.assertIn('class="pill nav-join-pill"', anon_guide)
        alice_guide = alice.get("/guide").get_data(as_text=True)
        self.assertNotIn("4 FREE GRADINGS A DAY FOR JOINING!", alice_guide)
        self.assertIn("My list", alice_guide)
        # Visitor-only join/sign-in links disappear for a signed-in user.
        self.assertNotIn("site-nav-join", alice_guide)
        self.assertNotIn('href="/join"', alice_guide)
        self.assertNotIn('href="/login"', alice_guide)
        self.assertIn('href="/logout"', alice_guide)
        self.assertIn('class="footer-cat-title"', anon_guide)

    def test_footer_categories_are_vertical_lists_with_the_disclaimer(self):
        anon = self.client_for()
        alice = self.client_for(self.alice)
        for client in (anon, alice):
            for path in ("/", "/guide"):
                html = client.get(path).get_data(as_text=True)
                self.assertIn('<footer class="site-footer"', html, path)
                foot = html.split('<footer class="site-footer"', 1)[1].split("</footer>", 1)[0]
                self.assertEqual(foot.count('class="footer-cat"'), 4, path)
                self.assertEqual(foot.count('class="footer-cat-title"'), 4, path)
                self.assertEqual(foot.count('class="footer-cat-list"'), 4, path)
                for title in ("Grade &amp; search", "Trade &amp; safety",
                              "Your account", "About &amp; legal"):
                    self.assertIn('<h2 class="footer-cat-title">%s</h2>' % title, foot, path)
                self.assertIn("Every grade on this site is only an estimate from photos.", foot, path)
                self.assertIn("PSA, BGS or CGC can give a different grade, or decline to grade the card.", foot, path)
                self.assertIn("Card deals are between the buyer and the seller.", foot, path)
                # The full brand block sits in every footer, the grader home too.
                self.assertIn('class="site-footer-brand"', foot, path)
                self.assertIn("<b>TCG CARD</b><em>GRADER</em>", foot, path)
                self.assertIn(
                    "Clear photo grades, a bright card search, and a friendly place to trade cards.",
                    foot, path,
                )
                self.assertIn("three-ui.js", html, path)

    def test_three_ui_script_and_vendor_library_are_shipped(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "static", "three-ui.js"), encoding="utf-8") as fh:
            ui = fh.read()
        self.assertIn("./vendor/three.module.min.js", ui)
        self.assertIn('id === "btn-card"', ui)
        # The label wrapper and its projection matrix make the text follow the 3D key.
        self.assertIn('className = "tw3d-label"', ui)
        self.assertIn("entry.label.style.transform", ui)
        self.assertIn("function restore(entry)", ui)
        self.assertNotIn("__tw3d", ui)
        with open(os.path.join(root, "static", "makeover.css"), encoding="utf-8") as fh:
            css = fh.read()
        self.assertIn(".tw3d > .tw3d-label", css)
        self.assertIn(".btn.google-btn > .tw3d-label", css)
        # The sign-in page Google button keeps its text on a phone.
        self.assertIn(".btn.google-btn.google-wide span { display: inline; }", css)
        vendor = os.path.join(root, "static", "vendor", "three.module.min.js")
        self.assertTrue(os.path.isfile(vendor))
        self.assertGreater(os.path.getsize(vendor), 500000)

    def test_removed_ebay_and_daily_ten_pages_are_gone(self):
        anon = self.client_for()
        alice = self.client_for(self.alice)
        removed = ["/daily", "/daily/ebay", "/daily/ebay.csv", "/list/ebay",
                   "/list/ebay.csv", "/ebay", "/ebay/go", "/feed"]
        for path in removed:
            self.assertEqual(anon.get(path).status_code, 404, path)
            self.assertEqual(alice.get(path).status_code, 404, path)
        fresh = self.client_for(self.bob)
        for path in ("/", "/search", "/trade", "/guide", "/dashboard", "/list", "/privacy"):
            html = fresh.get(path).get_data(as_text=True)
            for marker in ('href="/daily"', 'href="/ebay"', 'href="/feed"',
                           'href="/list/ebay"', "Daily ten", "eBay search",
                           "eBay sheet", "eBay listings"):
                self.assertNotIn(marker, html, "%s still has %s" % (path, marker))


if __name__ == "__main__":
    unittest.main()
