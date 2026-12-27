"""A won code and a card number stay on one line in the Mini App's windows, measured in Chromium (DESIGN_SYSTEM.md §6-7)."""

from __future__ import annotations

import unittest

from tests.test_ui_polish_browser_e2e import _launch, _Pages

SCRIPTS = ("miniapp/core.js", "fact-icons.js", "miniapp/rows.js", "wheel-face.js", "bank-names.js", "miniapp/render.js")
PAGE = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/shapes.css"><link rel="stylesheet" href="/static/miniapp.css"></head><body>
<div class="sheet is-pop" data-pop="won"><div class="sheet-panel"><div class="sheet-body" id="pop"></div></div></div>
<div class="sheet"><div class="sheet-panel"><div class="sheet-body" id="sheet"></div></div></div>
{"".join(f'<script src="/static/{name}"></script>' for name in SCRIPTS)}</body></html>"""
# The codes the club and the wheel give are «LOY» and eight letters.
LINES = """() => {
  const R = PGMini.render, line = (sel) => { const range = document.createRange(); range.selectNodeContents(document.querySelector(sel));
    return new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size; };
  document.getElementById('pop').innerHTML = R.rewardCodeHtml('LOY7K2QX9AB', 20);
  document.getElementById('sheet').innerHTML = R.rewardCodeHtml('LOY7K2QX9AB', 20)
    + R.topupPayHtml({ method: 'card', amount: 1, payment_id: 1, card_number: '6037991122334455', card_holder: 'نام خیلی بلند '.repeat(8) });
  const number = document.querySelector('.bank-card-number');
  return { pop: line('#pop .ticket-main > b'), sheet: line('#sheet .ticket-main > b'), card: line('.bank-card-number'),
           inside: number.scrollWidth <= number.clientWidth, wide: document.documentElement.scrollWidth - innerWidth };
}"""


class DrawnCardFitTests(unittest.TestCase):
    def test_a_code_and_a_card_number_stay_on_one_line_on_every_phone(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        server = _Pages({"/mini": PAGE})
        server.start()
        self.addCleanup(server.stop)
        with sync_playwright() as driver:
            browser = _launch(driver)
            for width in (320, 360, 390, 430):
                with self.subTest(width=width):
                    page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="reduce")
                    page.goto(f"http://127.0.0.1:{server.port}/mini")
                    self.assertEqual(page.evaluate(LINES), {"pop": 1, "sheet": 1, "card": 1, "inside": True, "wide": 0})
                    page.close()
            browser.close()


if __name__ == "__main__":
    unittest.main()
