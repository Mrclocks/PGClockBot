"""The published guide in Chromium: no page starts under its header or runs off a phone, its list of topics opens
over the page, and its search answers there."""

from __future__ import annotations

import threading
import unittest
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tests.test_ui_polish_browser_e2e import _launch

GUIDE = Path(__file__).resolve().parents[1] / "app" / "web" / "static" / "guide"
# The gap between the header and the first box, and what may stand out sideways.
MEASURE = """() => {
  const header = document.querySelector('.guide-topbar').getBoundingClientRect();
  const first = document.querySelector('.guide-main > *, .guide-article > *').getBoundingClientRect();
  const shapes = [...document.querySelectorAll('.guide-search, .guide-heading, .guide-acts > *')]
    .filter((el) => el.checkVisibility()).map((el) => el.getBoundingClientRect());
  return { gap: first.top - header.bottom, sideways: document.documentElement.scrollWidth - innerWidth,
           overlaps: shapes.some((a, i) => shapes.slice(i + 1).some((b) => a.left < b.right && b.left < a.right)),
           outside: shapes.some((r) => r.left < 0 || r.right > innerWidth) };
}"""


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return None


class GuidePagesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from playwright.sync_api import sync_playwright

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(GUIDE)))
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.playwright = sync_playwright().start()
        cls.browser = _launch(cls.playwright)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def open(self, path: str, width: int):
        page = self.browser.new_page(viewport={"width": width, "height": 700}, reduced_motion="reduce")
        self.addCleanup(page.close)
        page.goto(f"http://127.0.0.1:{self.server.server_port}/{path}", wait_until="domcontentloaded")
        return page

    def test_every_page_starts_below_its_header_and_fits_the_screen(self) -> None:
        pages = sorted(p.relative_to(GUIDE).as_posix() for p in GUIDE.glob("**/index.html"))
        for width in (320, 1280):
            page = self.open("index.html", width)
            for path in pages:
                with self.subTest(page=path, width=width):
                    page.goto(f"http://127.0.0.1:{self.server.server_port}/{path}", wait_until="domcontentloaded")
                    self.assertEqual(page.evaluate(MEASURE), {"gap": 24, "sideways": 0, "overlaps": False, "outside": False})

    def test_the_pictures_wear_the_theme_of_the_page(self) -> None:
        shown = "() => [...document.querySelectorAll('.guide-shot img')].filter((el) => el.checkVisibility()).map((el) => el.src.includes('-dark'))"
        for device in ("light", "dark"):
            page = self.browser.new_page(viewport={"width": 390, "height": 700}, color_scheme=device)
            self.addCleanup(page.close)
            page.goto(f"http://127.0.0.1:{self.server.server_port}/home/index.html", wait_until="domcontentloaded")
            for chosen in ("", "light", "dark"):
                with self.subTest(device=device, chosen=chosen):
                    page.evaluate("(theme) => theme ? document.documentElement.setAttribute('data-theme', theme)"
                                  " : document.documentElement.removeAttribute('data-theme')", chosen)
                    self.assertEqual(set(page.evaluate(shown)), {(chosen or device) == "dark"})

    def test_the_menu_of_a_phone_opens_over_the_page_and_closes_again(self) -> None:
        page = self.open("domains/index.html", 390)
        links = page.locator(".guide-nav-link")
        self.assertFalse(links.first.is_visible())
        page.get_by_role("button", name="همهٔ موضوع‌ها").click()
        self.assertTrue(page.locator(".guide-nav-link.is-active").is_visible())
        self.assertTrue(page.url.endswith("/domains/index.html"), "it opens here instead of leaving the page")
        page.get_by_role("button", name="بستن", exact=True).click()
        self.assertFalse(links.first.is_visible())
        page.get_by_role("button", name="همهٔ موضوع‌ها").click()
        page.keyboard.press("Escape")
        self.assertFalse(links.first.is_visible())

    def test_the_search_takes_the_header_and_answers_under_it(self) -> None:
        page = self.open("domains/index.html", 390)
        page.get_by_role("button", name="جستجو در راهنما").click()
        page.keyboard.type("رسید")
        page.locator(".guide-search-hit").first.wait_for()
        self.assertFalse(page.locator(".guide-heading").is_visible())
        self.assertTrue(page.locator(".guide-search-hit .guide-tile svg").first.is_visible())
        page.get_by_role("button", name="بستن جستجو").click()
        self.assertTrue(page.locator(".guide-heading").is_visible())
        self.assertFalse(page.locator(".guide-search-hit").first.is_visible())


if __name__ == "__main__":
    unittest.main()
