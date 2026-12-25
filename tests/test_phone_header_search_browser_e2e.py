"""The panel search in the phone header of a page with a title of its own, in Chromium."""

from __future__ import annotations

import asyncio

from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

HEADER = """() => {
  const box = (el) => { const r = el.getBoundingClientRect(); return { left: r.left, right: r.right, width: r.width }; };
  const title = document.querySelector('.page-head h1');
  const buttons = [...document.querySelectorAll('.page-head-actions > *')].filter((el) => el.checkVisibility({ visibilityProperty: true }));
  return { title: box(document.querySelector('.page-title')), capsule: box(document.querySelector('.page-head-main')), actions: box(document.querySelector('.page-head-actions')),
           buttons: buttons.map((el) => box(el).width), cut: title.scrollWidth - title.clientWidth,
           sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth };
}"""


def _walk(html: str, width: int) -> dict:
    from playwright.sync_api import sync_playwright

    server = _Pages({"/users": html})
    server.start()
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="reduce")
            page.goto(f"http://127.0.0.1:{server.port}/users")
            found = {"header": page.evaluate(HEADER)}
            field = page.locator(".topbar [data-panel-search-input]")
            circle = page.locator(".topbar-search-glass").bounding_box()
            found["circle"] = (width - circle["x"] - circle["width"], circle["width"])
            found["gap"] = circle["x"] - found["header"]["capsule"]["right"]
            page.mouse.click(circle["x"] + circle["width"] / 2, circle["y"] + circle["height"] / 2)
            found["focused"] = field.evaluate("(el) => el === document.activeElement")
            found["hint"] = field.get_attribute("placeholder")
            found["list_hint"] = page.locator(".search-bar input[type=search], .search-bar input[name=q]").first.get_attribute("placeholder")
            found["field"] = field.evaluate("(el) => el.closest('.topbar-search').getBoundingClientRect().width")
            found["title_shown"] = page.locator(".page-head h1").is_visible()
            page.get_by_role("button", name="بستن جستجو").click()
            found["title_back"] = page.locator(".page-head h1").is_visible()
            page.set_viewport_size({"width": 1280, "height": 900})
            found["desktop"] = page.locator(".topbar-search-glass").is_visible()
            browser.close()
            return found
    finally:
        server.stop()


class PhoneHeaderSearchTests(RoutesHarness):
    async def test_every_page_opens_the_panel_search_from_its_own_header(self) -> None:
        html = (await self.call(OWNER_SESSION, "GET", "/users")).text
        for width in (320, 390):
            with self.subTest(width=width):
                found = await asyncio.to_thread(_walk, html, width)
                self.assertEqual(found["circle"], (16, 54), "the circle keeps one place on every page")
                self.assertEqual(found["gap"], 8, "and the title stands right beside it")
                self.assertTrue(found["focused"])
                self.assertGreaterEqual(found["field"], width - 40, "the field takes the whole header")
                self.assertFalse(found["title_shown"])
                self.assertTrue(found["title_back"], "closing the search gives the title back")
                self.assertNotEqual(found["hint"], found["list_hint"])
                self.assertFalse(found["desktop"], "the sidebar has the search there")

    async def test_the_header_holds_together_on_the_narrowest_phone(self) -> None:
        html = (await self.call(OWNER_SESSION, "GET", "/users")).text
        header = (await asyncio.to_thread(_walk, html, 320))["header"]
        self.assertEqual(header["buttons"], [46, 46])
        self.assertLess(header["actions"]["right"], header["title"]["left"])
        self.assertGreaterEqual(header["actions"]["left"], 0)
        self.assertEqual((header["cut"], header["sideways"]), (0, 0))
