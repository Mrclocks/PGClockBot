"""The sidebar's areas in Chromium: the keyboard opens one in place, and its pages are not said again in the page."""

from __future__ import annotations

import asyncio

from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

ROWS = "[...document.querySelectorAll('.area-page')].filter((a) => a.offsetHeight).map((a) => a.textContent.trim())"


PAGE = """(() => ({
  title: document.querySelector('.page-head h1').innerText.trim(),
  tabs: [...document.querySelectorAll('.main-body .section-tabs a')].filter((a) => a.getClientRects().length).length,
  folds: [...document.querySelectorAll('.area-toggle')].filter((b) => b.getClientRects().length).map((b) => b.getAttribute('aria-controls')),
}))()"""


def _pages_at(pages: dict[str, str], widths: tuple[int, ...]) -> dict[tuple[str, int], dict]:
    from playwright.sync_api import sync_playwright

    server = _Pages(pages)
    server.start()
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            page = browser.new_page(viewport={"width": widths[0], "height": 900}, reduced_motion="reduce")
            found = {}
            for path in pages:
                page.goto(f"http://127.0.0.1:{server.port}{path}")
                for width in widths:
                    page.set_viewport_size({"width": width, "height": 900})
                    found[path, width] = page.evaluate(PAGE)
            browser.close()
            return found
    finally:
        server.stop()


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

    async def test_the_pages_the_sidebar_lists_are_not_said_again_in_the_page(self) -> None:
        expected = {"/finance": ("منتظر", "مالی", 4), "/users": ("کاربران", "مشتری‌ها", 2), "/plans": ("پلن‌ها", "پلن‌ها", 0)}
        pages = {path: (await self.call(OWNER_SESSION, "GET", path)).text for path in expected}
        found = await asyncio.to_thread(_pages_at, pages, (1280, 901, 900, 390))
        for path, (page_name, area_name, tabs) in expected.items():
            for width in (1280, 901):
                with self.subTest(path=path, width=width):
                    self.assertEqual((found[path, width]["title"], found[path, width]["tabs"]), (page_name, 0))
            for width in (900, 390):
                with self.subTest(path=path, width=width):
                    here = found[path, width]
                    self.assertEqual((here["title"], here["tabs"]), (area_name, tabs or here["tabs"]))
                    self.assertGreater(here["tabs"], 1)
        self.assertNotIn("area-pages-finance", found["/finance", 1280]["folds"], "the open area stays open")
        self.assertIn("area-pages-customers", found["/finance", 1280]["folds"])
