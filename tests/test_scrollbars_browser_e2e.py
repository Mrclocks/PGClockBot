"""REAL browser E2E: with a mouse a scrollbar is a thin thread, and the sidebar and the windows have none."""

from __future__ import annotations

import unittest
from pathlib import Path


STATIC = Path(__file__).resolve().parents[1] / "app" / "web" / "static"
TALL = '<div style="height:900px;width:900px"></div>'
BOX = "display:block;position:static;max-height:none;padding:0;border:0;overflow:scroll;width:200px;height:200px"
BOXES = {"page": "main", "area": "tg-text", "side": "side", "window": "ui-modal-scroll", "chat": "asst-log"}
# The room each box gives to its bar.
ROOMS = "() => Object.fromEntries([...document.querySelectorAll('[data-box]')].map((el) => [el.id, el.offsetWidth - el.clientWidth]))"


class ScrollbarTests(unittest.TestCase):
    def test_boxes_have_a_thin_bar_or_none(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        boxes = "".join(f'<div id="{key}" data-box class="{name}" style="{BOX}">{TALL}</div>' for key, name in BOXES.items())
        with sync_playwright() as playwright:
            # Headless browsers hide every scrollbar unless told not to.
            browser = playwright.chromium.launch(ignore_default_args=["--hide-scrollbars"])
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 800})
                page.set_content(f'<!doctype html><html dir="rtl"><body class="ds">{boxes}</body></html>')
                for sheet in ("panel.css", "panel-ds.css", "panel-look.css", "assistant.css"):
                    page.add_style_tag(content=(STATIC / sheet).read_text(encoding="utf-8"))
                rooms = page.evaluate(ROOMS)
            finally:
                browser.close()
        self.assertEqual(rooms, {"page": 8, "area": 8, "side": 0, "window": 0, "chat": 0})


if __name__ == "__main__":
    unittest.main()
