"""REAL browser E2E: on a phone a meant sideways drag opens the tab beside the open one, and nothing else does
(DESIGN_SYSTEM.md §7). The touches are the browser's own, so its scrolling takes part."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

from tests.test_ui_polish_browser_e2e import _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness
from tests.test_delete_reason_browser_e2e import _launch

if TYPE_CHECKING:
    from playwright.sync_api import CDPSession, Page

# The page grows tall enough to scroll, and a press of a tab is noted instead of leaving the page.
READY = """() => { document.querySelector('.main-body').insertAdjacentHTML('beforeend',
    '<div class="card" id="room" style="height:1400px"><form method="post"><input id="typed" name="typed"></form>'
    + '<div id="strip" style="width:200px;overflow-x:auto"><div style="width:900px;height:60px"></div></div></div>');
  window.opened = []; window.addEventListener('click', (event) => { const link = event.target.closest('a[href]');
    if (link) { event.preventDefault(); event.stopPropagation(); window.opened.push(link.getAttribute('href')); } }, true);
  scrollTo(0, 200); }"""


def _drag(page: Page, start: tuple[int, int], by: tuple[int, int], *, bend: tuple[int, int] = (0, 0), hold: bool = False) -> CDPSession:
    """A finger that goes ``by`` from ``start``, then ``bend`` more, and is lifted unless ``hold``."""
    touch = page.context.new_cdp_session(page)
    x, y = start
    touch.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
    for way in (by, bend):
        for step in range(1, 11):
            if way != (0, 0):
                touch.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x + way[0] * step / 10, "y": y + way[1] * step / 10}]})
        x, y = x + way[0], y + way[1]
    if hold:
        page.wait_for_timeout(120)
    else:
        touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        page.wait_for_timeout(260)
    return touch


class TabSwipeTests(RoutesHarness):
    async def drive(self, steps: Callable[[Page], object], path: str = "/finance?tab=orders", *, is_phone: bool = True) -> object:
        response = await self.call(OWNER_SESSION, "GET", path)
        self.assertEqual(response.status_code, 200)

        def run() -> object:
            from playwright.sync_api import sync_playwright

            server = _Pages({"/page": response.text})
            server.start()
            try:
                with sync_playwright() as driver:
                    browser = _launch(driver)
                    try:
                        width = 390 if is_phone else 1280
                        page = browser.new_context(viewport={"width": width, "height": 800}, has_touch=True, is_mobile=is_phone).new_page()
                        page.goto(f"http://127.0.0.1:{server.port}/page")
                        page.evaluate(READY)
                        return steps(page)
                    finally:
                        browser.close()
            finally:
                server.stop()

        return await asyncio.to_thread(run)

    async def test_a_meant_drag_opens_the_tab_beside(self) -> None:
        def steps(page: Page) -> list[str]:
            _drag(page, (100, 400), (190, 6))
            page.evaluate("() => window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))")
            _drag(page, (300, 400), (-190, 6))
            opened = page.evaluate("window.opened")
            # The press was stopped here, as by the «leave the page?» of an upload: the page is not left empty.
            page.wait_for_function("() => !document.querySelector('.is-tab-part')", timeout=5000)
            return opened

        # The strip is right to left: the page before the open one stands on its right.
        self.assertEqual(await self.drive(steps), ["/finance?tab=payments", "/finance?tab=waiting"])

    async def test_scrolling_slanted_short_and_edge_drags_change_nothing(self) -> None:
        def steps(page: Page) -> dict:
            _drag(page, (200, 600), (10, -200))
            scrolled = page.evaluate("scrollY")
            _drag(page, (100, 400), (180, 130))
            _drag(page, (200, 600), (0, -60), bend=(180, 0))
            _drag(page, (100, 400), (110, 0))
            _drag(page, (10, 400), (250, 0))
            _drag(page, (382, 400), (-250, 0))
            left = page.evaluate("() => [...document.querySelectorAll('.is-tab-part, .is-next')].length")
            return {"opened": page.evaluate("window.opened"), "scrolled": scrolled > 300, "left": left}

        self.assertEqual(await self.drive(steps), {"opened": [], "scrolled": True, "left": 0})

    async def test_a_field_a_sideways_row_an_open_window_and_unsaved_words_keep_the_page(self) -> None:
        def steps(page: Page) -> list[str]:
            def at(selector: str) -> tuple[int, int]:
                page.locator(selector).scroll_into_view_if_needed()
                box = page.locator(selector).bounding_box()
                return int(box["x"] + 30), int(box["y"] + box["height"] / 2)

            _drag(page, at("#typed"), (200, 0))
            _drag(page, at("#strip"), (200, 0))
            page.evaluate("() => document.body.insertAdjacentHTML('beforeend', '<div class=\"ui-modal open\" id=\"over\" hidden></div>')")
            _drag(page, (100, 500), (200, 0))
            page.evaluate("() => document.getElementById('over').remove()")
            page.locator("#typed").focus()
            page.keyboard.type("x")
            _drag(page, (100, 500), (200, 0))
            return page.evaluate("window.opened")

        self.assertEqual(await self.drive(steps), [])

    async def test_the_page_follows_the_finger_names_the_tab_and_gives_little_at_the_end(self) -> None:
        look = """() => ({ moved: Math.round(new DOMMatrix(getComputedStyle(document.getElementById('room')).transform).m41),
          strip: Math.round(new DOMMatrix(getComputedStyle(document.querySelector('.section-tabs')).transform).m41),
          next: (document.querySelector('.section-tabs .is-next') || document.body).getAttribute('href') || '',
          wide: document.documentElement.scrollWidth > innerWidth })"""

        def held_at(moved: int) -> Callable[[Page], dict]:
            return lambda page: (_drag(page, (100, 400), (moved, 0), hold=True), page.evaluate(look))[1]

        short, passed = await self.drive(held_at(100)), await self.drive(held_at(150))
        self.assertEqual(short, {"moved": 100, "strip": 0, "next": "", "wide": False})
        self.assertEqual(passed, {"moved": 150, "strip": 0, "next": "/finance?tab=payments", "wide": False})

        def end(page: Page) -> list:
            touch = _drag(page, (300, 700), (-200, 0), hold=True)
            held = page.evaluate(look)
            touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            page.wait_for_timeout(260)
            return [held, page.evaluate(look)["moved"], page.evaluate("window.opened")]

        held, after, opened = await self.drive(end, "/users")
        self.assertEqual((held["moved"], held["next"], after, opened), (-36, "", 0, []))

    async def test_a_short_page_is_dragged_by_its_footer_and_its_empty_space_but_not_by_its_header(self) -> None:
        # Only the strip and one low card are left above the footer.
        shorten = """() => { const page = document.querySelector('.main-body'), strip = page.querySelector('.section-tabs');
          page.replaceChildren(page.querySelector('.page-head'), strip); scrollTo(0, 0);
          page.insertAdjacentHTML('beforeend', '<div class="card" style="height:60px"></div>'); }"""
        find = """(selector) => { for (let y = 60; y < innerHeight; y += 4) { const node = document.elementFromPoint(100, y);
          if (node && (selector === '#main' ? node.id === 'main' && y > 250 : node.closest(selector))) return y; } return 0; }"""

        def steps(page: Page) -> dict:
            page.evaluate(shorten)
            opened = {}
            for place in (".site-footer", "#main"):
                y = page.evaluate(find, place)
                self.assertGreater(y, 0, place)
                page.evaluate("() => { window.opened = []; window.dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true })); }")
                _drag(page, (100, y), (190, 0))
                opened[place] = page.evaluate("window.opened")
            page.evaluate("() => { window.opened = []; }")
            title = page.locator(".page-head-main").bounding_box()
            _drag(page, (100, int(title["y"] + title["height"] / 2)), (190, 0))
            return {**opened, "header": page.evaluate("window.opened")}

        beside = ["/finance?tab=payments"]
        self.assertEqual(await self.drive(steps), {".site-footer": beside, "#main": beside, "header": []})

    async def test_a_computer_keeps_its_page(self) -> None:
        def steps(page: Page) -> list[str]:
            _drag(page, (400, 400), (600, 0))
            return page.evaluate("window.opened")

        self.assertEqual(await self.drive(steps, is_phone=False), [])
