"""What the real panel shows between a tap and a late page: the next page's name and place in the menu, and grey cards."""

from __future__ import annotations

import asyncio

from tests.test_ui_polish_browser_e2e import _launch, _Pages
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

SEEN = """() => {
  const box = (sel) => { const r = document.querySelector(sel).getBoundingClientRect(); return [r.left, r.right, r.top].map(Math.round); };
  const column = () => { const main = document.querySelector('.main-body'), r = main.getBoundingClientRect(), room = getComputedStyle(main);
    return [r.left + parseFloat(room.paddingLeft), r.right - parseFloat(room.paddingRight), r.top].map(Math.round); };
  const cover = document.getElementById('page-wait');
  const card = document.querySelector('.page-wait-card');
  const shapes = ['.page-head .page-head-main', innerWidth < 901 ? '.bottom-dock-bar' : '.area-nav'];
  return {
    hidden: cover.hidden, title: document.querySelector('.page-head h1').innerText.trim(),
    back: Boolean(document.querySelector('.page-head .page-back')), scroll: [scrollY, document.querySelector('.main').scrollTop],
    menu: [...document.querySelectorAll(innerWidth < 901 ? '.bottom-dock-item.is-active' : '.area-item.is-active')].map((a) => a.textContent.trim().split(/\\s/)[0]),
    tabs: [...document.querySelectorAll('.section-tabs a.active')].map((a) => a.getAttribute('href')),
    card: card && box('.page-wait-card'), column: column(),
    covered: shapes.filter((sel) => { const r = document.querySelector(sel).getBoundingClientRect();
      return cover.contains(document.elementFromPoint((r.left + r.right) / 2, (r.top + r.bottom) / 2)); }),
  };
}"""


def _tap(html: str, link: str, *, width: int, opened: str = "") -> tuple[dict, dict, dict]:
    from playwright.sync_api import sync_playwright

    server = _Pages({"/finance": html})
    server.start()
    try:
        with sync_playwright() as pw:
            browser = _launch(pw)
            page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="reduce")
            page.goto(f"http://127.0.0.1:{server.port}/finance?tab=orders")
            if opened:
                page.click(opened)
            before = page.evaluate(SEEN)
            page.route("**/*", lambda route: route.fulfill(status=204))  # asked for, and does not come
            page.locator(link).first.click(no_wait_after=True)
            page.wait_for_function("!document.getElementById('page-wait').hidden")
            during = page.evaluate(SEEN)
            page.evaluate("window.dispatchEvent(new Event('pageshow'))")
            after = page.evaluate(SEEN)
            browser.close()
            return before, during, after
    finally:
        server.stop()


class PageWaitTests(RoutesHarness):
    async def _page(self) -> str:
        return (await self.call(OWNER_SESSION, "GET", "/finance?tab=orders")).text

    async def test_the_menu_and_the_title_turn_to_the_next_page_and_back(self) -> None:
        html = await self._page()
        for width, menu, here, there in ((390, ".bottom-dock-bar", "مالی", "مشتری‌ها"), (1280, ".area-nav", "سفارش‌ها", "کاربران")):
            with self.subTest(width=width):
                before, during, after = await asyncio.to_thread(_tap, html, f'{menu} a[href="/users"]', width=width)
                self.assertEqual((before["title"], before["menu"]), (here, ["مالی"]))
                self.assertEqual((during["title"], during["menu"], during["back"]), (there, ["مشتری‌ها"], False))
                self.assertEqual(during["covered"], [], "the header and the menu stay above the grey cards")
                self.assertEqual(during["card"][:2], before["column"][:2], "the grey cards stand in the page's own column")
                self.assertEqual(during["scroll"], before["scroll"])
                self.assertEqual({k: v for k, v in after.items() if k != "card"}, {k: v for k, v in before.items() if k != "card"})

    async def test_a_page_behind_a_list_has_its_own_name_and_an_arrow(self) -> None:
        html = await self._page()
        _, during, _ = await asyncio.to_thread(_tap, html, '.area-nav a[href="/plans"]', width=1280,
                                               opened='[aria-controls="area-pages-store"]')
        self.assertEqual((during["title"], during["back"]), ("پلن‌ها", True))

    async def test_a_pressed_tab_stays_in_its_place(self) -> None:
        html = await self._page()
        before, during, _ = await asyncio.to_thread(_tap, html, '.section-tabs a[href="/finance?tab=payments"]', width=390)
        self.assertEqual(during["tabs"], ["/finance?tab=payments"])
        self.assertEqual(during["title"], before["title"])
        self.assertGreater(during["card"][2], before["card"][2] if before["card"] else 0)
