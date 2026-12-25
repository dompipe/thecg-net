"""Tests for the site guide JSON and the tiny site assistant."""

import json
import os
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as web  # noqa: E402
from grader import assistant  # noqa: E402


class AssistantTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self._patch = unittest.mock.patch.dict(os.environ, {"CARDER_DATA": self._temp.name})
        self._patch.start()
        self.addCleanup(self._patch.stop)
        self.client = web.app.test_client()

    def test_site_guide_json_has_channels_nested_steps_and_links(self):
        data = assistant.guide()
        self.assertEqual(data["schema_version"], 1)
        self.assertIn("first come, first serve", data["ordering"]["rule"])
        self.assertIn("lichtenstein_pass", data)
        self.assertGreaterEqual(len(data["thesaurus"]), 30)
        self.assertGreaterEqual(len(data["connectors"]), 5)
        self.assertGreaterEqual(len(data["channels"]), 30)
        self.assertGreaterEqual(len(data["example_questions"]), 10)
        self.assertGreaterEqual(len(data["navigation"]), 4)

        self.assertNotIn("api_endpoints", data)
        routes = {row["route"] for row in data["channels"]}
        for route in ("/", "/card", "/search", "/trade", "/chat", "/cgstore",
                      "/slab-lookup", "/forms", "/join", "/login", "/dashboard",
                      "/list", "/pay", "/verify", "/store",
                      "/report", "/report-transaction", "/feedback", "/review",
                      "/users", "/analytics",
                      "/buyer-protection", "/seller-protection", "/privacy",
                      "/terms", "/guide", "/assistant"):
            self.assertIn(route, routes, route)
        for hidden in ("/moderation", "/mod-status", "/alerts", "/id-checks"):
            self.assertNotIn(hidden, routes)

        nested = 0
        links_total = 0
        for channel in data["channels"]:
            for field in ("id", "channel", "title", "route", "where_it_goes",
                          "purpose", "why", "who", "steps", "links"):
                self.assertIn(field, channel, channel.get("id"))
            self.assertTrue(str(channel["why"]).strip(), channel["id"])
            self.assertTrue(channel["steps"], channel["id"])
            for step in channel["steps"]:
                self.assertTrue(step.get("title"), channel["id"])
                self.assertTrue(step.get("do"), channel["id"])
                if step.get("substeps"):
                    nested += 1
                    for sub in step["substeps"]:
                        self.assertTrue(sub.get("title"))
                        self.assertTrue(sub.get("do"))
            for link in channel["links"]:
                links_total += 1
                for field in ("text", "href", "goes_to", "what_to_do", "why"):
                    self.assertTrue(link.get(field), (channel["id"], link))
        self.assertGreaterEqual(nested, 8)
        self.assertGreaterEqual(links_total, 100)

        # Every nav link is a public route or is listed in the nav menu itself.
        hrefs = set()
        for menu in data["navigation"]:
            for link in menu["links"]:
                hrefs.add(link["href"])
                self.assertTrue(link["goes_to"])
                self.assertTrue(link["what_to_do"])
                self.assertTrue(link.get("why"))
        for href in ("/", "/search", "/trade", "/cgstore", "/slab-lookup", "/pay",
                     "/login", "/join", "/dashboard", "/verify", "/store", "/analytics",
                     "/users", "/guide", "/assistant", "/forms",
                     "/buyer-protection", "/seller-protection", "/review", "/feedback",
                     "/privacy", "/terms", "/list", "/logout"):
            self.assertIn(href, hrefs)

        # Public guide must not expose backend routes, staff tools or owner details.
        blob = json.dumps(data).lower()
        for secret in ("api_endpoints", "/api/", "baboonxiv@", "inland14@", "site.env",
                       "vapid", "/moderation", "/mod-status", "/id-checks", "/alerts",
                       "admin account", "moderation team", "owner email", "server supports",
                       "passkey support", "/site-guide.json", "site guide json"):
            self.assertNotIn(secret, blob, secret)
        for channel in data["channels"]:
            for link in channel["links"]:
                href = str(link.get("href"))
                self.assertFalse(href.startswith((
                    "/api/", "/moderation", "/mod-status", "/id-checks", "/alerts",
                    "/paypal/", "/auth/", "/id-check", "/logout", "/cgstore/store/",
                    "/chat?with=", "/report?user=", "/report-transaction?order=",
                    "/login?next=")), (channel["id"], href))
                self.assertNotIn("<", href, (channel["id"], href))
                if href.startswith("/"):
                    self.assertNotIn("?", href, (channel["id"], href))

    def test_thesaurus_expansion_and_channel_matching(self):
        expanded = assistant.analyze_prompt("how do I get my card checked")
        self.assertIn("grade", expanded["concepts"])
        self.assertIn("card", expanded["concepts"])
        cases = {
            "How do I grade a card?": "grader",
            "Where do I buy cards?": "cgstore",
            "How do I sell a card on Trade?": "trade",
            "Where do I look up a PSA cert?": "slab-lookup",
            "How do I verify my ID?": "verify",
            "How do I make the $2 submission worksheet?": "forms",
            "How do I report a transaction?": "report-transaction",
            "How do I leave feedback with stars and a note?": "feedback",
            "How do I chat with a seller?": "chat",
            "How much is the month pass and the trial?": "pay",
            "Why do I need to verify my ID?": "verify",
            "Why does the site have a store banner?": "store-banner",
            "How do I create a store banner?": "store-banner",
            "How do I report a seller?": "report-user",
            "where is my list": "list",
        }
        for question, expected in cases.items():
            result = assistant.answer(question)
            self.assertEqual(result["channel"], expected, question)

    def test_memory_followups_next_location_more_and_reset(self):
        first = assistant.answer("How do I create a store banner?")
        self.assertEqual(first["channel"], "store-banner")
        memory = first["memory"]
        self.assertEqual(memory["last_channel"], "store-banner")

        nxt = assistant.answer("what next", memory)
        self.assertEqual(nxt["channel"], "store-banner")
        self.assertTrue(nxt["memory_used"])
        self.assertIn("Picking up from the last topic.", nxt["reply"])
        self.assertIn("Here is step 2:", nxt["reply"])
        self.assertEqual(nxt["focus_step"], 2)
        self.assertIn("2. Create a store", nxt["reply"])
        self.assertNotIn("-> /", nxt["reply"])

        nxt2 = assistant.answer("next", nxt["memory"])
        self.assertEqual(nxt2["focus_step"], 3)
        self.assertIn("3. Share the invite link", nxt2["reply"])

        where = assistant.answer("where does it go", nxt2["memory"])
        self.assertTrue(where["memory_used"])
        self.assertIn("What you can do there:", where["reply"])
        self.assertIn("The steps on this page:", where["reply"])
        self.assertNotIn("/store", where["reply"])
        self.assertNotIn("-> /", where["reply"])
        self.assertEqual(where["channel"], "store-banner")

        more = assistant.answer("tell me more", where["memory"])
        self.assertTrue(more["memory_used"])
        self.assertIn("Picking up from the last topic.", more["reply"])
        self.assertIn("What you can do:", more["reply"])
        self.assertIn("7. Remove a seat or leave", more["reply"])

        cleared = assistant.answer("reset", more["memory"])
        self.assertEqual(cleared["memory"]["last_channel"], "")
        self.assertEqual(cleared["memory"]["turns"], [])
        self.assertIn("starting fresh", cleared["reply"])

        lost = assistant.answer("what next", cleared["memory"])
        self.assertEqual(lost["channel"], "")
        self.assertIn("I am not sure which page you mean yet", lost["reply"])

    def test_assistant_page_api_and_no_json_link(self):
        page = self.client.get("/assistant")
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        for text in ("Site assistant", "assistant-form", "assistant.js",
                     "How do I grade a card?", "Ask in your own words", "assistant-input",
                     "Close chat", "assistant-close", "assistant-feedback",
                     "Open chat again", "Sign in and give feedback"):
            self.assertIn(text, html)
        self.assertNotIn("site-guide.json", html)
        self.assertNotIn("guide JSON", html)

        # A signed-in close prompt uses the same feedback form fields.
        with unittest.mock.patch.object(web, "_page_user", return_value={
                "id": "u1", "name": "Test", "email": "test@example.com"}):
            signed_in = self.client.get("/assistant")
            self.assertEqual(signed_in.status_code, 200)
            signed_html = signed_in.get_data(as_text=True)
            for text in ('action="/feedback"', 'name="stars"', 'name="note"',
                         'name="feeling"', 'Send feedback'):
                self.assertIn(text, signed_html)
            self.assertNotIn("Sign in and give feedback", signed_html)

        # The JSON stays internal to the assistant and is not served.
        guide_res = self.client.get("/site-guide.json")
        self.assertEqual(guide_res.status_code, 404)
        self.assertEqual(self.client.get("/assistant").status_code, 200)

        res = self.client.post("/api/assistant", json={"message": "How do I grade a card?"})
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["channel"], "grader")
        self.assertEqual(payload["route"], "/")
        self.assertIn("Card Grader:", payload["reply"])
        self.assertIn("What you can do:", payload["reply"])
        self.assertIn("1. Open the grader", payload["reply"])
        self.assertIn("2.1 Camera path", payload["reply"])
        self.assertIn("Save to my list", payload["reply"])
        self.assertIn("You can also press:", payload["reply"])
        self.assertNotIn("-> /", payload["reply"])
        self.assertNotIn("(/", payload["reply"])
        self.assertNotIn("https://", payload["reply"])
        self.assertNotIn("/paypal/", payload["reply"])
        self.assertNotIn("memory", payload)
        self.assertTrue(payload["links"])
        self.assertTrue(payload["suggestions"])
        for link in payload["links"]:
            self.assertNotIn("<", link["href"])
            self.assertFalse(link["href"].startswith(("/paypal/", "/auth/", "/id-check")))

        # Session memory carries across API calls in the same client.
        res = self.client.post("/api/assistant", json={"message": "what next"})
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertEqual(payload["channel"], "grader")
        self.assertTrue(payload["memory_used"])
        self.assertIn("Here is step 2:", payload["reply"])
        self.assertEqual(payload["focus_step"], 2)

        # Empty input is refused; an unknown question gets examples.
        res = self.client.post("/api/assistant", json={"message": "   "})
        self.assertEqual(res.status_code, 400)
        res = self.client.post("/api/assistant", json={"message": "zzzz qqqq"})
        self.assertEqual(res.status_code, 200)
        lost = res.get_json()
        self.assertFalse(lost["ok"] and lost["channel"])
        self.assertIn("I am not sure which page you mean yet", lost["reply"])
        self.assertTrue(lost["suggestions"])

        # Removed private topics do not match hidden pages.
        for hidden in ("What does the moderation page do?", "How do I turn on phone alerts?"):
            res = self.client.post("/api/assistant", json={"message": hidden})
            self.assertEqual(res.status_code, 200)
            payload = res.get_json()
            self.assertEqual(payload["channel"], "", hidden)
        res = self.client.post("/api/assistant", json={"message": "How do I review license checks?"})
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertNotEqual(payload["route"], "/id-checks")
        self.assertNotIn("/id-checks", payload["reply"])

    def test_help_drawer_renders_on_site_pages(self):
        for path in ("/", "/guide", "/search"):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 200, path)
            html = res.get_data(as_text=True)
            for text in ('id="help-drawer"', 'id="help-drawer-open"',
                         'id="help-drawer-x"', 'id="help-drawer-backdrop"',
                         'class="assistant-drawer assistant-root"', "assistant.js",
                         "data-help-open", "Ask me about grading",
                         "assistant-form", "assistant-log"):
                self.assertIn(text, html, path)
            self.assertNotIn("site-guide.json", html)

        # The /assistant page keeps the full page and does not duplicate the drawer.
        page = self.client.get("/assistant")
        self.assertEqual(page.status_code, 200)
        page_html = page.get_data(as_text=True)
        self.assertIn('class="panel assistant-panel assistant-root"', page_html)
        self.assertNotIn('id="help-drawer"', page_html)

        # Signed-in users get the feedback form in the drawer too.
        with unittest.mock.patch.object(web, "_page_user", return_value={
                "id": "u1", "name": "Test", "email": "test@example.com"}):
            signed = self.client.get("/guide")
            self.assertEqual(signed.status_code, 200)
            signed_html = signed.get_data(as_text=True)
            self.assertIn('action="/feedback"', signed_html)
            self.assertIn('name="stars"', signed_html)
            self.assertIn("Send feedback", signed_html)
            self.assertNotIn("Feedback needs a signed-in account", signed_html)

    def test_why_questions_return_channel_and_link_reasons(self):
        res = self.client.post("/api/assistant", json={"message": "Why do I need to verify my ID?"})
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertEqual(payload["channel"], "verify")
        self.assertIn("Why it is here:", payload["reply"])
        self.assertIn("Why: This link is here so you can", payload["reply"])
        self.assertTrue(payload["links"])
        for link in payload["links"]:
            self.assertTrue(link.get("why"), link)
            self.assertNotIn("<", link["href"])

        res = self.client.post("/api/assistant", json={"message": "why"})
        self.assertEqual(res.status_code, 200)
        follow = res.get_json()
        self.assertEqual(follow["channel"], "verify")
        self.assertTrue(follow["memory_used"])
        self.assertIn("Why it is here:", follow["reply"])

        res = self.client.post("/api/assistant", json={"message": "Why does the site have a store banner?"})
        self.assertEqual(res.status_code, 200)
        banner = res.get_json()
        self.assertEqual(banner["channel"], "store-banner")
        self.assertIn("Why it is here:", banner["reply"])
        self.assertIn("Why: ", banner["reply"])

    def test_assistant_answers_problem_tips_and_is_public(self):
        res = self.client.post("/api/assistant", json={
            "message": "Camera not working on the grader"})
        self.assertEqual(res.status_code, 200)
        payload = res.get_json()
        self.assertEqual(payload["channel"], "grader")
        self.assertIn("If it does not work:", payload["reply"])
        self.assertIn("Camera blocked", payload["reply"])
        self.assertNotIn("Traceback", payload["reply"])


if __name__ == "__main__":
    unittest.main()
