"""REAL browser E2E: the Mini App's tabs follow a sideways drag as the panel's do (DESIGN_SYSTEM.md §7), and only on its screens."""

from __future__ import annotations

import json
import unittest

from jinja2 import Environment, FileSystemLoader

from tests.test_tab_swipe_browser_e2e import _drag
from tests.test_ui_polish_browser_e2e import WEB, _launch, _Pages

TELEGRAM = """window.Telegram = { WebApp: new Proxy({ initData: 'query_id=x&hash=y', initDataUnsafe: {}, version: '8.0', colorScheme: 'light',
  themeParams: {}, isVersionAtLeast: () => true, BackButton: { show() {}, hide() {}, onClick() {} },
  HapticFeedback: { impactOccurred() {}, notificationOccurred() {}, selectionChanged() {} } }, { get: (all, key) => key in all ? all[key] : () => {} }) };"""
NAV = [{"id": key, "label": key, "icon": "home", "badge": 0} for key in ("home", "customers", "finance", "store", "settings")]
ME = {
    "persona": "admin", "name": "A", "currency": "تومان", "shop": None, "sections": [], "theme": {"accent": "", "accent_fg": ""}, "nav": NAV,
    "customer": {"wallet": 0, "wallet_pay_enabled": False, "qr_enabled": False, "commerce_allowed": False,
                 "home": {"service_count": 0, "attention": [], "recent": []}},
}
OPS = {
    "stats": {}, "can_review": True, "can_tickets": True, "work": [], "trend": [], "pages": {}, "today": None, "shop": None, "shortcuts": [],
    "rights": {"customers": True, "orders": True, "payments": True, "report": True, "resellers": True}, "has_children": False,
}
OPEN = "() => (document.querySelector('.view > .seg [aria-pressed=true]') || { dataset: {} }).dataset.tab"
# Measured in one step: an arriving answer redraws the view, so an element found first may be gone when it is measured.
STRIP_TOP = "() => document.querySelector('.view > .seg').getBoundingClientRect().top"


class MiniAppTabSwipeTests(unittest.TestCase):
    def setUp(self) -> None:
        from playwright.sync_api import sync_playwright

        html = Environment(loader=FileSystemLoader(str(WEB / "templates")), autoescape=True).get_template("miniapp.html").render(app_version="1")
        server = _Pages({"/miniapp/": html})
        server.start()
        self.addCleanup(server.stop)
        driver = sync_playwright()
        browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(browser.close)
        self.page = browser.new_context(viewport={"width": 390, "height": 800}, has_touch=True, is_mobile=True).new_page()
        self.page.route("**/telegram-web-app.js*", lambda route: route.fulfill(content_type="text/javascript", body=TELEGRAM))
        self.page.route("**/api/mini/**", self.answer)
        self.page.goto(f"http://127.0.0.1:{server.port}/miniapp/")
        self.page.wait_for_selector(".tabbar button")

    @staticmethod
    def answer(route) -> None:
        url = route.request.url
        body = ME if url.endswith("/me") else OPS if url.endswith("/ops") else {"items": [], "total": 0, "has_more": False}
        route.fulfill(content_type="application/json", body=json.dumps(body))

    def go(self, view: str) -> None:
        self.page.evaluate("(view) => PGMini.app.go(view)", view)
        self.page.wait_for_selector(".view > .seg")

    def drag(self, x: int, by: tuple[int, int], y: int = 500) -> str:
        _drag(self.page, (x, y), by)
        self.page.wait_for_timeout(120)
        return self.page.evaluate(OPEN)

    def test_a_drag_opens_the_tab_beside_and_stops_at_the_ends(self) -> None:
        self.go("customers")
        self.assertEqual([self.drag(100, (190, 6)) for _ in range(3)], ["resellers", "support", "support"])
        self.assertEqual([self.drag(300, (-190, 6)) for _ in range(3)], ["resellers", "users", "users"])
        # Nothing stays moved or faded after the last drag.
        self.assertEqual(self.page.evaluate("document.querySelectorAll('.is-tab-part[style*=translate], .is-next').length"), 0)

    def test_a_short_or_downward_drag_and_the_strip_itself_change_nothing(self) -> None:
        self.go("finance")
        strip_top = self.page.evaluate(STRIP_TOP)
        for x, by, y in ((100, (60, 0), 500), (100, (60, 190), 400), (100, (190, 0), int(strip_top + 20)), (8, (300, 0), 500)):
            with self.subTest(by=by, y=y):
                self.assertEqual(self.drag(x, by, y), "waiting")

    def test_a_window_keeps_the_tab_under_it(self) -> None:
        self.go("customers")
        self.page.evaluate("PGMini.app.ACTIONS['staff-search']()")
        self.page.wait_for_selector("#sheet:not([hidden])")
        self.assertEqual(self.drag(100, (190, 0), 700), "users")


if __name__ == "__main__":
    unittest.main()
