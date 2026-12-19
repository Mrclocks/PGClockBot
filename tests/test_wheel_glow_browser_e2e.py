"""REAL browser E2E: the lucky wheel's landed-prize glow ends fully transparent, and never shows under reduced motion."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tests.test_delete_reason_browser_e2e import _launch

ROOT = Path(__file__).resolve().parents[1]
SHEET = ROOT / "app" / "web" / "static" / "miniapp.css"
PAGE = """<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8" />
<link rel="stylesheet" href="{sheet}" /></head><body>
<svg viewBox="-100 -100 200 200" width="200" height="200"><path id="win" class="wheel-win" d="M0 0 L0 -84 A84 84 0 0 1 84 0 Z"/></svg>
</body></html>"""
OPACITY = "() => Number(getComputedStyle(document.getElementById('win')).opacity)"
# Six --motion-slow (380 ms) steps, and a margin.
AFTER_GLOW_MS = 6 * 380 + 400


class WheelGlowTests(unittest.TestCase):
    def test_the_glow_shows_then_leaves_nothing_and_stays_off_under_reduced_motion(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
            page_file = Path(tmp) / "wheel.html"
            page_file.write_text(PAGE.format(sheet=SHEET.as_uri()), encoding="utf-8")
            browser = _launch(playwright)
            try:
                page = browser.new_page()
                page.goto(page_file.as_uri())
                page.wait_for_timeout(380)
                during = page.evaluate(OPACITY)
                page.wait_for_timeout(AFTER_GLOW_MS)
                after = page.evaluate(OPACITY)
                calm = browser.new_page(reduced_motion="reduce")
                calm.goto(page_file.as_uri())
                calm.wait_for_timeout(380)
                reduced = calm.evaluate(OPACITY)
            finally:
                browser.close()
        self.assertGreater(during, 0.05, "the landed prize glows once the wheel stops")
        self.assertEqual(after, 0, "nothing of the glow stays on the wheel")
        self.assertEqual(reduced, 0, "reduced motion shows no glow")


if __name__ == "__main__":
    unittest.main()
