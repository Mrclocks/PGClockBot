"""Guide catalog + built static help site."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from tests.api_sources import family_source

ROOT = Path(__file__).resolve().parents[1]


class GuideCatalogTests(unittest.TestCase):
    def test_topics_have_required_fields(self):
        from app.services.guide_catalog import NAV_ORDER, TOPICS, topic

        self.assertEqual(set(NAV_ORDER), set(TOPICS))
        for tid in NAV_ORDER:
            t = topic(tid)
            assert t is not None
            self.assertTrue(t["title"])
            self.assertTrue(t["summary"])
            self.assertTrue(t["slug"])
            self.assertTrue(t["nav_group"])

    def test_help_href_default_and_external(self):
        from app.services import guide_catalog as gc

        gc.panel_help_payload.cache_clear()
        href = gc.help_href("plans")
        self.assertTrue(href.startswith("/help/plans"))

    def test_every_guide_page_asks_for_its_font_before_its_text(self):
        """A font that comes after the text breaks the lines anew and moves the page."""
        guide = ROOT / "app" / "web" / "static" / "guide"
        for page in guide.rglob("index.html"):
            with self.subTest(page=page.parent.name):
                head = page.read_text(encoding="utf-8").split("</head>", 1)[0]
                fonts = re.findall(r'<link rel="preload" href="([^"]+)" as="font"', head)
                self.assertEqual([(page.parent / font).resolve().is_file() for font in fonts], [True])

    def test_built_guide_present(self):
        guide = ROOT / "app" / "web" / "static" / "guide"
        self.assertTrue((guide / "index.html").is_file())
        self.assertTrue((guide / "plans" / "index.html").is_file())
        self.assertTrue((guide / "search-index.json").is_file())
        self.assertTrue((guide / "catalog.json").is_file())
        html = (guide / "plans" / "index.html").read_text(encoding="utf-8")
        self.assertIn("پلن‌ها", html)
        self.assertIn("guide-search", html)
        self.assertIn("guide-nav-group-title", html)
        self.assertIn("guide-pager-btn", html)
        self.assertIn("guide-tile--orange", html)
        self.assertIn('data-panel-path="/plans"', html)
        # A question of the page opens its answer.
        self.assertIn('<details class="guide-qa"', html)
        css = (guide / "guide.css").read_text(encoding="utf-8")
        # Light and dark, one fade, clear of the phone's cut-outs, no motion when the visitor asked for none.
        self.assertIn(':root[data-theme="dark"]', css)
        self.assertIn("prefers-color-scheme: dark", css)
        self.assertEqual(css.count("gradient("), 1, "only what scrolls under the header fades")
        self.assertIn("env(safe-area-inset-top", css)
        self.assertIn("env(safe-area-inset-bottom", css)
        self.assertIn("prefers-reduced-motion", css)
        self.assertNotIn("&lt;div", html)
        self.assertNotIn("{% for", html)

    def test_tables_are_scroll_wrapped(self):
        guide = ROOT / "app" / "web" / "static" / "guide"
        roles = (guide / "roles" / "index.html").read_text(encoding="utf-8")
        self.assertIn("guide-table-wrap", roles)
        self.assertIn("<table>", roles)
        css = (guide / "guide.css").read_text(encoding="utf-8")
        self.assertIn(".guide-table-wrap", css)
        self.assertIn("overflow: auto", css)
        js = (guide / "guide.js").read_text(encoding="utf-8")
        self.assertIn("resolveGuideHref", js)

    def test_the_guide_follows_the_theme_chosen_in_the_panel(self):
        guide = ROOT / "app" / "web" / "static" / "guide"
        base = (ROOT / "app" / "web" / "templates" / "base.html").read_text(encoding="utf-8")
        self.assertIn("panel-theme", base)
        self.assertIn("panel-theme", (guide / "guide-theme.js").read_text(encoding="utf-8"))
        html = (guide / "plans" / "index.html").read_text(encoding="utf-8")
        self.assertLess(html.index("guide-theme.js"), html.index("guide.css"))

    def test_search_index_hrefs_are_guide_root_relative(self):
        import json

        guide = ROOT / "app" / "web" / "static" / "guide"
        items = json.loads((guide / "search-index.json").read_text(encoding="utf-8"))
        self.assertGreater(len(items), 5)
        for it in items:
            href = it["href"]
            self.assertFalse(href.startswith("../"), msg=href)
            self.assertFalse(href.startswith("/"), msg=href)
            self.assertTrue(
                href.endswith("/index.html") or href.endswith("index.html"),
                msg=href,
            )
            slug = href.split("/")[0]
            self.assertTrue((guide / slug / "index.html").is_file(), msg=href)
        js = (guide / "guide.js").read_text(encoding="utf-8")
        self.assertIn("resolveGuideHref(h.href)", js)
        self.assertIn("guideRoot +", js)

    def test_help_mounted_in_app_factory(self):
        src = family_source("app")
        self.assertIn('"/help"', src)
        self.assertIn("help_docs", src)
        self.assertIn("path.startswith(\"/help\")", src)

    def test_every_page_leads_to_its_guide_and_settings_to_the_whole_guide(self):
        web = ROOT / "app" / "web"
        footer = (web / "templates" / "_site_footer.html").read_text(encoding="utf-8")
        self.assertIn('href="{{ page_guide.href }}"', footer)
        settings = (web / "templates" / "panel_settings.html").read_text(encoding="utf-8")
        self.assertIn('<a class="hub-row" href="/help/">', settings)
        # The guide opens as a page of its own, never as a box over the panel.
        self.assertNotIn(".page-help-pop", (web / "static" / "panel.css").read_text(encoding="utf-8"))
        js = (web / "static" / "panel.js").read_text(encoding="utf-8")
        self.assertNotIn("placeHelpPop", js)
        self.assertNotIn("details.page-help", js)



if __name__ == "__main__":
    unittest.main()


class GuideCoverageTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_every_help_link_in_templates_points_to_a_real_topic(self):
        from app.services.guide_catalog import TOPICS

        used = set()
        for path in (self.ROOT / "app/web/templates").rglob("*.html"):
            used.update(re.findall(r"help=['\"]([a-z-]+)['\"]", path.read_text(encoding="utf-8")))
        self.assertEqual(used - set(TOPICS), set())

    def test_every_topic_has_a_source_page_a_built_page_and_a_nav_slot(self):
        from app.services.guide_catalog import NAV_ORDER, TOPICS

        for topic_id, meta in TOPICS.items():
            with self.subTest(topic=topic_id):
                self.assertTrue((self.ROOT / "docs/guide/pages" / f"{meta['slug']}.md").is_file())
                self.assertTrue((self.ROOT / "app/web/static/guide" / meta["slug"] / "index.html").is_file())
                self.assertIn(topic_id, NAV_ORDER)

    # Not panel pages of their own: what has no footer (sign-in, setup, Mini App, a window) and old addresses that redirect.
    WITHOUT_GUIDE = ("/login", "/logout", "/setup", "/miniapp", "/assistant/window", "/payments", "/orders", "/principals",
                     "/update", "/notifications", "/menu-layout")

    def test_every_panel_page_ends_with_the_link_to_its_guide(self):
        """The link at the end is the only way from a page to its guide, so a new page must be in guide_links."""
        from fastapi.responses import HTMLResponse
        from fastapi.routing import APIRoute

        from app.api.app import create_api_app
        from app.services.guide_links import guide_topic_id

        pages = {
            route.path for route in create_api_app().routes
            if isinstance(route, APIRoute) and "GET" in route.methods and route.response_class is HTMLResponse
        } - {"/"}
        self.assertGreater(len(pages), 50)
        missing = {path for path in pages if guide_topic_id(path) is None}
        self.assertEqual({path for path in missing if not path.startswith(self.WITHOUT_GUIDE)}, set())

    def test_every_menu_page_and_settings_tab_has_its_own_guide(self):
        from app.services.guide_catalog import TOPICS
        from app.services.guide_links import guide_topic_id
        from app.services.users import SETTINGS_TABS

        for topic_id, meta in TOPICS.items():
            path, _, query = meta["panel"].partition("?")
            if path == "/help/":
                continue
            with self.subTest(topic=topic_id):
                self.assertIsNotNone(guide_topic_id(path, dict(re.findall(r"(\w+)=(\w+)", query)).get("tab", "")))
        self.assertEqual(guide_topic_id("/users/12/edit"), "users")
        self.assertEqual(guide_topic_id("/finance/payg"), "payg")
        self.assertEqual(guide_topic_id("/finance", "delivery"), "delivery-failed")
        self.assertEqual(guide_topic_id("/pg/users/bulk"), "pg-users")
        self.assertIsNone(guide_topic_id("/setup"))
        for tab in SETTINGS_TABS:
            key = tab[0] if isinstance(tab, (tuple, list)) else tab
            with self.subTest(tab=key):
                self.assertIn(guide_topic_id("/settings", key), TOPICS)
