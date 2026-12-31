"""Every button of the Mini App shows its body where it stands, and one that is off is grey and readable (DESIGN_SYSTEM.md §2)."""

from __future__ import annotations

import unittest
from pathlib import Path

from tests.test_ui_polish_browser_e2e import _launch, _Pages

ROOT = Path(__file__).resolve().parents[1]
AUDIT = (ROOT / "scripts" / "ui_audit_page.cjs").read_text(encoding="utf-8")
MEASURE = f"() => {{ const module = {{}}; {AUDIT}\nreturn measureContrast().map((found) => `${{found.rule}} ${{found.text}}`); }}"
# A red button stands on the page's grey and on a card, «دوباره» on a notice, and a sold-out purchase is off.
PAGE = """<!doctype html><html lang="fa" dir="rtl" data-theme="THEME"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/miniapp.css"></head><body><main id="app"><div class="view">
<button class="btn block is-soft-danger" type="button">حذف سرویس</button>
<div class="card"><button class="btn is-soft-danger" type="button">رد</button> <button class="btn ghost is-copied" type="button">کپی شد</button></div>
<div class="note is-long"><span class="note-text">اطلاعات این سرویس پیدا نشد.</span><button class="btn ghost sm" type="button">دوباره</button></div>
<div class="error-box"><span class="note-text">اتصال برقرار نشد.</span><button class="btn ghost sm" type="button">دوباره</button></div>
<div class="card"><button class="btn" type="button" id="off" disabled>ادامهٔ خرید</button> <button class="btn ghost" type="button" id="plain" disabled>انصراف</button></div>
</div></main></body></html>"""
BODIES = "() => ['off', 'plain'].map((id) => getComputedStyle(document.getElementById(id)).backgroundColor)"


class MiniAppButtonBodyTests(unittest.TestCase):
    def test_no_button_melts_into_what_it_stands_on(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        server = _Pages({f"/{theme}": PAGE.replace("THEME", theme) for theme in ("light", "dark")})
        server.start()
        self.addCleanup(server.stop)
        with sync_playwright() as driver:
            browser = _launch(driver)
            for theme in ("light", "dark"):
                with self.subTest(theme=theme):
                    page = browser.new_page(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
                    page.goto(f"http://127.0.0.1:{server.port}/{theme}")
                    self.assertEqual(page.evaluate(MEASURE), [])
                    coloured, neutral = page.evaluate(BODIES)
                    self.assertEqual(coloured, neutral, "a blue button that is off is as grey as any other")
                    page.close()
            browser.close()


if __name__ == "__main__":
    unittest.main()
