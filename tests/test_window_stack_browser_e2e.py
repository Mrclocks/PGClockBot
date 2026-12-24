"""REAL browser: a window opened from another one is one step; every way back goes one step and keeps the text.

Skipped when Playwright is not installed.
"""

from __future__ import annotations

import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
PAGE = """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8" /></head><body>
<button id="open" type="button" data-modal-open="modal-a">باز</button>
<div class="ui-modal ds" id="modal-a" hidden><div class="ui-modal-backdrop" data-modal-close></div>
  <div class="ui-modal-panel"><div class="ui-modal-head"><button type="button" class="icon-btn" data-modal-close>×</button></div>
  <input id="reply" /><button id="next" type="button" data-modal-open="modal-b">بعدی</button></div></div>
<div class="ui-modal ds" id="modal-b" hidden><div class="ui-modal-backdrop" data-modal-close></div>
  <div class="ui-modal-panel"><div class="ui-modal-head"><button type="button" class="icon-btn" data-modal-close>×</button></div></div></div>
<script src="/static/window-stack.js"></script><script src="/static/panel.js"></script></body></html>"""


class WindowStackE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # pragma: no cover
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        from tests.test_delete_reason_browser_e2e import _launch

        cls.playwright = sync_playwright().start()
        cls.addClassCleanup(cls.playwright.stop)
        cls.browser = _launch(cls.playwright)
        cls.addClassCleanup(cls.browser.close)

    def setUp(self) -> None:
        self.page = self.browser.new_page(reduced_motion="reduce")
        self.addCleanup(self.page.close)
        self.page.route("http://panel.test/*", lambda route: route.fulfill(content_type="text/html", body=PAGE))
        self.page.route("http://panel.test/static/*", lambda route: route.fulfill(
            content_type="application/javascript",
            body=(STATIC / route.request.url.rsplit("/", 1)[1]).read_text(encoding="utf-8")))
        self.page.goto("http://panel.test/before")
        self.page.goto("http://panel.test/list")
        self.page.click("#open")
        self.page.fill("#reply", "نیمه‌کاره")
        self.page.evaluate("document.getElementById('next').click()")
        self.assert_open("modal-b")

    def assert_open(self, *expected: str) -> None:
        self.page.wait_for_function(
            "ids => [...document.querySelectorAll('.ui-modal.open')].map(el => el.id).join() === ids", arg=",".join(expected))

    def test_the_phones_back_goes_one_step_and_then_leaves(self) -> None:
        self.page.evaluate("history.back()")
        self.assert_open("modal-a")
        self.assertEqual(self.page.input_value("#reply"), "نیمه‌کاره")
        self.page.evaluate("history.back()")
        self.assert_open()
        self.assertTrue(self.page.url.endswith("/list"))
        self.page.evaluate("history.back()")
        self.page.wait_for_url("**/before")

    def test_escape_and_the_back_button_go_one_step(self) -> None:
        self.page.keyboard.press("Escape")
        self.assert_open("modal-a")
        self.page.evaluate("document.getElementById('next').click()")
        self.assert_open("modal-b")
        self.page.evaluate("document.querySelector('#modal-b .window-back').click()")
        self.assert_open("modal-a")
        self.page.keyboard.press("Escape")
        self.assert_open()
        self.assertFalse(self.page.evaluate("document.body.classList.contains('modal-open')"))

    def test_back_after_closing_by_hand_leaves_the_page_at_once(self) -> None:
        self.page.keyboard.press("Escape")
        self.assert_open("modal-a")
        self.page.keyboard.press("Escape")
        self.assert_open()
        self.page.evaluate("history.back()")
        self.page.wait_for_url("**/before")


if __name__ == "__main__":
    unittest.main()
