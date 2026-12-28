"""REAL browser: a modal with unsaved edits asks before it closes; an untouched one just closes.

Skipped when Playwright is not installed.
"""

from __future__ import annotations

import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
PAGE = """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8" />
<meta name="csrf-token" content="e2e" /></head><body>
<button id="open" type="button" data-modal-open="modal-x">باز</button>
<div class="ui-modal" id="modal-x" hidden><div class="ui-modal-backdrop" data-modal-close></div>
  <div class="ui-modal-panel" role="dialog"><button id="close" type="button" data-modal-close>بستن</button>
  <form method="post" action="/x"><input id="name" name="name" value="نقره‌ای" /></form></div></div>
<div class="ui-modal" id="modal-confirm" hidden><div class="ui-modal-backdrop" data-modal-close></div>
  <div class="ui-modal-panel" role="dialog"><h2 id="confirm-title">تأیید</h2>
  <form id="confirm-form" action="#" method="post" data-panel-validate="0" novalidate>
    <p id="confirm-message"></p><div id="confirm-reason-slot" hidden></div>
    <button type="submit" id="confirm-submit">تأیید</button>
  </form></div></div>
<script src="/static/modal-unsaved.js" defer></script><script src="/static/panel.js"></script></body></html>"""


class ModalUnsavedE2E(unittest.TestCase):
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
        self.page.route("http://panel.test/", lambda route: route.fulfill(content_type="text/html", body=PAGE))
        self.page.route("http://panel.test/static/*", lambda route: route.fulfill(
            content_type="application/javascript",
            body=(STATIC / route.request.url.rsplit("/", 1)[1]).read_text(encoding="utf-8")))
        self.page.goto("http://panel.test/")
        self.page.click("#open")
        self.page.wait_for_selector("#modal-x.open")

    def is_open(self, modal_id: str) -> bool:
        return self.page.evaluate("id => document.getElementById(id).classList.contains('open')", modal_id)

    def test_an_untouched_modal_closes_at_once(self) -> None:
        self.page.click("#name")
        self.page.click("#close")
        self.assertFalse(self.is_open("modal-x"))
        self.assertFalse(self.is_open("modal-confirm"))

    def test_an_edited_modal_asks_and_closes_only_after_a_yes(self) -> None:
        for how in ("click", "escape"):
            with self.subTest(how=how):
                self.page.fill("#name", f"طلایی {how}")
                self.page.click("#close") if how == "click" else self.page.keyboard.press("Escape")
                self.page.wait_for_selector("#modal-confirm.open")
                self.assertTrue(self.is_open("modal-x"))
                self.page.keyboard.press("Escape")
                self.assertFalse(self.is_open("modal-confirm"))
                self.assertTrue(self.is_open("modal-x"))
                self.page.click("#close")
                self.page.wait_for_selector("#modal-confirm.open")
                self.page.click("#confirm-submit")
                self.page.wait_for_function("!document.getElementById('modal-x').classList.contains('open')")
                self.page.click("#open")
                self.page.wait_for_selector("#modal-x.open")

    def test_a_form_that_stores_every_change_at_once_closes_without_a_question(self) -> None:
        self.page.evaluate("document.querySelector('#modal-x form').setAttribute('data-saves-itself', '')")
        self.page.fill("#name", "طلایی")
        self.page.click("#close")
        self.assertFalse(self.is_open("modal-x"))
        self.assertFalse(self.is_open("modal-confirm"))

    def test_an_edit_that_was_undone_is_not_an_edit(self) -> None:
        self.page.click("#name")
        self.page.fill("#name", "طلایی")
        self.page.fill("#name", "نقره‌ای")
        self.page.click("#close")
        self.assertFalse(self.is_open("modal-x"))

    def test_a_question_keeps_its_field_until_it_is_gone_and_the_next_one_starts_empty(self) -> None:
        ask = "options => { window.panelConfirm(options); }"
        self.page.emulate_media(reduced_motion="no-preference")
        for options in ({"requireReason": True}, {"confirmPhrase": "repair"}):
            with self.subTest(options=options):
                self.page.evaluate(ask, options)
                field = "#confirm-reason-slot input, #confirm-reason-slot textarea"
                self.page.wait_for_selector(field)
                fields_while_closing = self.page.evaluate(
                    """field => { document.querySelector('#modal-confirm [data-modal-close]').click();
                       return [document.querySelector('#modal-confirm').classList.contains('is-closing'),
                               document.querySelectorAll(field).length]; }""", field)
                self.assertEqual(fields_while_closing, [True, 1])
                self.page.wait_for_function("document.getElementById('modal-confirm').hidden")
                self.page.evaluate(ask, {})
                self.assertEqual(self.page.locator(field).count(), 0)
                self.page.click("#confirm-submit")
                self.page.wait_for_function("document.getElementById('modal-confirm').hidden")


if __name__ == "__main__":
    unittest.main()
