"""The window that chooses the home page's shortcuts, in Chromium: saved at once, in order, and back when refused."""

from __future__ import annotations

import unittest
from pathlib import Path
from urllib.parse import parse_qsl

from app.api.app import templates
from app.services.home_shortcuts import DEFAULT_KEYS, Shortcut, arrange
from tests.test_ui_polish_browser_e2e import _launch

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
KEYS = (*DEFAULT_KEYS, "a", "b", "c", "d", "e")
AVAILABLE = tuple(Shortcut(key, key, f"/{key}", "users") for key in KEYS)
WINDOW = '{% from "_home_widgets.html" import shortcut_tiles, shortcut_window with context %}{{ shortcut_tiles(s) }}{{ shortcut_window(s) }}'


LINKED = """<!DOCTYPE html><html dir="rtl"><body><button type="button" data-modal-open="modal-x">جدید</button>
<div class="ui-modal" id="modal-x" hidden><div class="ui-modal-panel" role="dialog"><button type="button" data-modal-close>بستن</button></div></div>
<div class="ui-modal" id="modal-y" hidden><div class="ui-modal-panel" role="dialog"></div></div>
<script src="/static/fa-number.js"></script><script src="/static/panel.js"></script><script src="/static/panel-ds.js"></script></body></html>"""


class BrowserTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from playwright.sync_api import sync_playwright

        cls.playwright = sync_playwright().start()
        cls.browser = _launch(cls.playwright)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()


class LinkedWindowTests(BrowserTestCase):
    """A shortcut such as «کاربر جدید» leads to a page and opens the window its address names."""

    def open(self, address: str) -> None:
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.page.route("**/*", lambda route: route.fulfill(body=LINKED, content_type="text/html; charset=utf-8"))
        self.page.route("**/static/*", lambda route: route.fulfill(
            body=(STATIC / route.request.url.rsplit("/", 1)[1]).read_text(encoding="utf-8"), content_type="text/javascript"))
        self.page.goto(f"http://panel.test/{address}")

    def test_the_window_opens_and_a_refresh_does_not_open_it_again(self) -> None:
        self.open("users?q=1#modal-x")
        self.page.wait_for_selector("#modal-x.open")
        self.assertEqual(self.page.url, "http://panel.test/users?q=1")

    def test_a_window_the_page_has_no_button_for_stays_closed(self) -> None:
        self.open("users#modal-y")
        self.page.wait_for_function("() => window.PanelDs")
        self.assertEqual(self.page.locator(".ui-modal.open").count(), 0)


class ShortcutWindowTests(BrowserTestCase):
    def setUp(self) -> None:
        self.page = self.browser.new_page()
        self.addCleanup(self.page.close)
        self.saves: list[list[str]] = []
        self.refusal: str | None = None
        self.page.route("**/*", self.serve)
        self.page.goto("http://panel.test/home")
        self.page.evaluate("() => document.getElementById('modal-home-shortcuts').removeAttribute('hidden')")

    def serve(self, route) -> None:
        url = route.request.url
        if url.endswith("/home/shortcuts"):
            body = route.request.post_data or ""
            chosen = [part.split("\r\n\r\n", 1)[1].split("\r\n", 1)[0] for part in body.split("------") if 'name="shortcut"' in part]
            chosen = chosen or [value for name, value in parse_qsl(body) if name == "shortcut"]
            self.saves.append(chosen)
            if self.refusal:
                route.fulfill(status=400, body=self.refusal, content_type="text/plain; charset=utf-8")
            else:
                html = templates.env.get_template("_home_shortcut_tiles.html").render(shortcuts=arrange(AVAILABLE, chosen))
                route.fulfill(body=html, content_type="text/html; charset=utf-8")
        elif "home-shortcuts.js" in url:
            route.fulfill(body=(STATIC / "home-shortcuts.js").read_text(encoding="utf-8"), content_type="text/javascript")
        elif url.endswith("/home"):
            html = templates.env.from_string(WINDOW).render(s=arrange(AVAILABLE, DEFAULT_KEYS), csrf_token="t")
            route.fulfill(body=f'<!DOCTYPE html><html dir="rtl"><body>{html}</body></html>', content_type="text/html; charset=utf-8")
        else:
            route.fulfill(status=404, body="")

    def tiles(self) -> list[str]:
        return self.page.locator(".home-create-item").all_inner_texts()

    def switch(self, key: str) -> None:
        self.page.locator(f"#shortcut-{key}").evaluate("(box) => box.click()")

    def move(self, key: str, step: int) -> None:
        self.page.locator(f'[data-shortcut-row]:has(#shortcut-{key}) [data-step="{step}"]').evaluate("(b) => b.click()")

    def wait_for_tiles(self, *keys: str) -> None:
        self.page.wait_for_function(
            "(keys) => [...document.querySelectorAll('.home-create-item')].map((a) => a.innerText.trim()).join() === keys", arg=",".join(keys)
        )

    def test_a_switch_and_an_arrow_are_saved_at_once_and_the_tiles_follow(self) -> None:
        self.switch("a")
        self.wait_for_tiles(*DEFAULT_KEYS, "a")
        self.move("a", -1)
        self.wait_for_tiles("sale", "user", "plan", "a", "broadcast")
        self.assertEqual(self.saves[-1], ["sale", "user", "plan", "a", "broadcast"])

    def rows(self) -> list[str]:
        return self.page.locator("[data-shortcut-row] input").evaluate_all("(boxes) => boxes.map((box) => box.value)")

    def test_the_default_choice_comes_back_in_its_own_order(self) -> None:
        button = self.page.locator("[data-shortcut-default]")
        self.assertTrue(button.is_disabled())
        self.switch("d")
        self.switch("sale")
        self.wait_for_tiles("user", "plan", "broadcast", "d")
        button.evaluate("(b) => b.click()")
        self.wait_for_tiles(*DEFAULT_KEYS)
        self.assertEqual(self.saves[-1], list(DEFAULT_KEYS))
        self.assertEqual(self.rows(), list(KEYS))
        self.assertTrue(button.is_disabled())

    def test_what_is_on_stands_first_and_what_is_turned_off_returns_to_its_place(self) -> None:
        self.switch("d")
        self.switch("b")
        self.assertEqual(self.rows(), [*DEFAULT_KEYS, "d", "b", "a", "c", "e"])
        self.switch("user")
        self.assertEqual(self.rows(), ["sale", "plan", "broadcast", "d", "b", "user", "a", "c", "e"])
        self.switch("d")
        self.assertEqual(self.rows(), ["sale", "plan", "broadcast", "b", "user", "a", "c", "d", "e"])
        self.wait_for_tiles("sale", "plan", "broadcast", "b")
        self.assertEqual(self.saves[-1], ["sale", "plan", "broadcast", "b"])

    def test_a_refused_switch_puts_the_rows_back(self) -> None:
        self.refusal = "نشد"
        self.switch("e")
        self.page.locator("[data-shortcut-problem]").wait_for()
        self.assertEqual(self.rows(), list(KEYS))
        self.assertFalse(self.page.locator("#shortcut-e").is_checked())

    def test_an_arrow_passes_the_rows_that_are_off(self) -> None:
        self.switch("d")
        self.wait_for_tiles(*DEFAULT_KEYS, "d")
        self.move("d", -1)
        self.wait_for_tiles("sale", "user", "plan", "d", "broadcast")

    def test_the_ninth_cannot_be_turned_on(self) -> None:
        for key in "abcd":
            self.switch(key)
        self.wait_for_tiles(*KEYS[:8])
        self.assertTrue(self.page.locator("#shortcut-e").is_disabled())
        self.switch("a")
        self.assertFalse(self.page.locator("#shortcut-e").is_disabled())

    def test_a_refused_change_goes_back_and_says_why(self) -> None:
        self.refusal = "نشد"
        self.switch("user")
        problem = self.page.locator("[data-shortcut-problem]")
        problem.wait_for()
        self.assertEqual(problem.inner_text().strip(), "نشد")
        self.assertTrue(self.page.locator("#shortcut-user").is_checked())
        self.assertEqual(self.tiles(), list(DEFAULT_KEYS))

    def test_a_page_body_that_arrives_late_does_not_bring_the_former_tiles_back(self) -> None:
        former = self.page.locator("[data-shortcut-tiles]").evaluate("(el) => el.outerHTML")
        self.switch("sale")
        self.wait_for_tiles("user", "plan", "broadcast")
        self.page.evaluate("""(html) => {
          document.querySelector('[data-shortcut-tiles]').outerHTML = html;
          document.dispatchEvent(new CustomEvent('panel-widgets-ready'));
        }""", former)
        self.assertEqual(self.tiles(), ["user", "plan", "broadcast"])


if __name__ == "__main__":
    unittest.main()
