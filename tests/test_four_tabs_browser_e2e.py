"""The four pages of an area share the width of a phone: no tab is reached by scrolling the strip."""

from __future__ import annotations

import asyncio
import re

from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

STRIP = re.compile(r'(<nav class="section-tabs area-tabs[^"]*"[^>]*>).*?(</nav>)', re.S)
LABELS = ("کاربران", "اشتراک‌ها", "زیرمجموعه‌ها", "پشتیبانی")
OVERFLOW = "(() => { const strip = document.querySelector('.area-tabs'); return strip.scrollWidth - strip.clientWidth; })()"


def _strip(count: str) -> str:
    badge = f' <b class="nav-count">{count}</b>' if count else ""
    links = [f'<a href="#" class="{"active" if label == LABELS[0] else ""}">{label}' for label in LABELS]
    return "</a>".join(links) + badge + "</a>"


def _overflows(html: str, widths: tuple[int, ...]) -> dict[int, int]:
    from playwright.sync_api import sync_playwright

    server = _Pages({"/users": html})
    server.start()
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            page = browser.new_page(viewport={"width": widths[0], "height": 800}, reduced_motion="reduce")
            page.goto(f"http://127.0.0.1:{server.port}/users")
            found = {}
            for width in widths:
                page.set_viewport_size({"width": width, "height": 800})
                found[width] = page.evaluate(OVERFLOW)
            browser.close()
            return found
    finally:
        server.stop()


class FourTabsTests(RoutesHarness):
    async def test_every_tab_is_in_sight_on_a_phone(self) -> None:
        page = (await self.call(OWNER_SESSION, "GET", "/users")).text
        self.assertRegex(page, STRIP)
        for count, widths in (("", (430, 390, 375, 360, 320)), ("۳", (430, 390, 375, 360))):
            with self.subTest(count=count):
                html = STRIP.sub(lambda found, count=count: found[1] + _strip(count) + found[2], page, count=1)
                self.assertEqual(await asyncio.to_thread(_overflows, html, widths), dict.fromkeys(widths, 0))
