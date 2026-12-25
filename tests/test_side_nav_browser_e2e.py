"""The sidebar's areas in Chromium: the keyboard opens one in place, and the phone does not show the sidebar."""

from __future__ import annotations

import asyncio

from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

ROWS = "[...document.querySelectorAll('.area-page')].filter((a) => a.offsetHeight).map((a) => a.textContent.trim())"


def _walk(html: str) -> dict:
    from playwright.sync_api import sync_playwright

    server = _Pages({"/finance": html})
    server.start()
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            page = browser.new_page(viewport={"width": 1280, "height": 900}, reduced_motion="reduce")
            page.goto(f"http://127.0.0.1:{server.port}/finance")
            found = {"start": page.evaluate(ROWS), "address": page.url}
            button = page.locator('[aria-controls="area-pages-customers"]')
            button.focus()
            page.keyboard.press("Enter")
            found["opened"] = page.evaluate(ROWS)
            found["expanded"] = button.get_attribute("aria-expanded")
            page.keyboard.press("Tab")
            found["next"] = page.evaluate("document.activeElement.getAttribute('href')")
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Space")
            found["closed"] = page.evaluate(ROWS)
            found["stayed"] = page.url == found["address"]
            page.set_viewport_size({"width": 390, "height": 844})
            found["phone"] = page.evaluate("document.querySelector('.area-nav').getBoundingClientRect().width")
            browser.close()
            return found
    finally:
        server.stop()


class SideNavKeyboardTests(RoutesHarness):
    async def test_the_keyboard_opens_an_area_without_leaving_the_page(self) -> None:
        response = await self.call(OWNER_SESSION, "GET", "/finance?tab=orders")
        found = await asyncio.to_thread(_walk, response.text)
        finance = ["منتظر", "سفارش‌ها", "پرداخت‌ها", "گزارش"]
        self.assertEqual(found["start"], finance)
        self.assertEqual(found["opened"], ["کاربران", "پشتیبانی", *finance])
        self.assertEqual(found["expanded"], "true")
        self.assertEqual(found["next"], "/users")
        self.assertEqual(found["closed"], finance)
        self.assertTrue(found["stayed"])
        self.assertEqual(found["phone"], 0)
