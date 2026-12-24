"""Number boxes look like the lists (Persian digits, «٬») while the value they hold and send stays plain."""

from __future__ import annotations

import unittest

from tests.test_ui_polish_browser_e2e import _launch, _Pages

STYLES = "".join(f'<link rel="stylesheet" href="/static/{name}.css">' for name in ("fonts", "panel", "panel-ds", "panel-look"))
PAGE = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="light"><meta charset="utf-8">{STYLES}
<body class="ds"><div class="ds-unit"><input id="box" inputmode="numeric" dir="ltr" value="1234567890"></div>
<div class="ds-unit"><input id="persian" dir="ltr" value="۱۲۳۴۵۶۷۸۹۰"></div>
<div class="ds-unit"><input id="port" inputmode="numeric" data-latin dir="ltr" value="1234567890"></div>
<div class="ds-unit"><input id="plain" dir="ltr" value="1234567890"></div>
<div class="ds-unit"><input id="code" inputmode="numeric" autocomplete="one-time-code" dir="ltr" value="1234567890"></div></body></html>"""


class NumberBoxTests(unittest.TestCase):
    @staticmethod
    def digits(page, key: str) -> bytes:
        """The picture of the middle of one box: its digits, without the rounded ends that touch the next box."""
        box = page.locator(f"#{key}").bounding_box()
        return page.screenshot(clip={"x": 200, "y": box["y"] + 10, "width": 180, "height": 26})

    def test_a_number_box_draws_persian_digits_and_keeps_its_value(self) -> None:
        from playwright.sync_api import sync_playwright

        server = _Pages({"/boxes": PAGE})
        server.start()
        try:
            with sync_playwright() as pw:
                browser = _launch(pw)
                page = browser.new_page(viewport={"width": 390, "height": 600}, reduced_motion="reduce")
                page.goto(f"http://127.0.0.1:{server.port}/boxes")
                page.evaluate("() => Promise.all([400, 600, 700].map((weight) => document.fonts.load(`${weight} 16px Vazirmatn`)))")
                page.screenshot()  # the first frame may still draw the fallback font
                drawn = {key: self.digits(page, key) for key in ("box", "persian", "port", "plain", "code")}
                self.assertEqual(drawn["box"], drawn["persian"])
                self.assertEqual([drawn["port"], drawn["code"]], [drawn["plain"]] * 2, "an id and a code stay latin")
                self.assertNotEqual(drawn["box"], drawn["plain"])
                self.assertEqual(page.locator("#box").input_value(), "1234567890")
                browser.close()
        finally:
            server.stop()
