"""REAL browser: the main button stays at the bottom of a window whose footer stands outside its forms."""

from __future__ import annotations

from pathlib import Path

from tests.test_home_shortcuts_browser_e2e import BrowserTestCase

STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
PAGE = """<!doctype html><html lang="fa" dir="rtl"><head><meta charset="utf-8" /><meta name="csrf-token" content="e2e" /></head><body>
<button id="open" type="button" data-modal-open="modal-t">باز</button>
<div class="ui-modal" id="modal-t" hidden><div class="ui-modal-panel" role="dialog">
  <form method="post" action="/reply" id="reply"><textarea name="body"></textarea></form>
  <form method="post" action="/close" id="shut"><button type="submit">بستن</button></form>
  <div class="ui-modal-sticky-save"><button type="submit" id="send" class="btn" form="reply">ارسال</button></div>
</div></div><script src="/static/fa-number.js"></script><script src="/static/panel.js"></script></body></html>"""


class FooterOutsideTheFormTests(BrowserTestCase):
    def test_it_is_pinned_to_the_window_and_still_sends_its_own_form(self) -> None:
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.route("http://panel.test/", lambda route: route.fulfill(content_type="text/html", body=PAGE))
        page.route("http://panel.test/static/*", lambda route: route.fulfill(
            content_type="application/javascript",
            body=(STATIC / route.request.url.rsplit("/", 1)[1]).read_text(encoding="utf-8")))
        page.goto("http://panel.test/")
        page.click("#open")
        page.wait_for_selector("#modal-t.open")
        self.assertTrue(page.evaluate("document.getElementById('send').closest('.ui-modal-sticky-save').parentElement.matches('.ui-modal-panel')"))
        self.assertEqual(page.evaluate("document.getElementById('send').form.id"), "reply")
