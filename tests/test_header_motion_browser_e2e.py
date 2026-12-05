"""REAL browser E2E: while the header search has the keyboard, the page holds still and only the results list
scrolls (following the page's scroll from script lagged a frame behind on iOS, so the open search shook and then
settled).

The page is the real settings template with the stylesheets read from disk and header-motion.js, served by a small
local server.
"""

from __future__ import annotations

import re
import threading
import time
import unittest
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from tests.test_delete_reason_browser_e2e import _free_port, _launch
from tests.test_message_variables_entry import OWNER, _page

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "web" / "static"
PHONE = {"width": 390, "height": 844}


def _html(*, script_src: str, extra_css: str = "") -> str:
    """The settings template as a phone dashboard (title row in the page), with only header-motion.js."""
    html = _page("settings.html", "/settings", OWNER, query=b"tab=general", tabs=[], tab="general",
                 is_panel_settings=True, env_values={})
    html = html.replace('data-page-head="capsule"', 'data-page-head="flow"')
    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.S)
    return html.replace("</head>", f'<style>{extra_css}</style><script src="{script_src}" defer></script></head>', 1)


class _Server:
    """Two pages and /static on a free local port, for a real cross-document page transition."""

    def __init__(self, html: str) -> None:
        self.port = _free_port()
        app = FastAPI()
        app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

        @app.get("/{name}")
        async def page(name: str) -> HTMLResponse:
            return HTMLResponse(html)

        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def __enter__(self) -> _Server:
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5)


class HeaderMotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:  # optional dependency in some environments
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        cls._sync_playwright = staticmethod(sync_playwright)

    def test_the_page_holds_still_while_the_header_search_has_the_keyboard(self) -> None:
        def drag(page, x: int, y: int, dy: int) -> None:
            cdp = page.context.new_cdp_session(page)
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [{"x": x, "y": y}]})
            for step in range(1, 11):
                cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [{"x": x, "y": y - dy * step // 10}]})
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            page.wait_for_timeout(300)

        with _Server(_html(script_src="/static/header-motion.js", extra_css=".main-body{min-height:3000px}")) as server, \
                self._sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                page = browser.new_page(viewport=PHONE, is_mobile=True, has_touch=True)
                page.goto(f"http://127.0.0.1:{server.port}/one")
                page.wait_for_timeout(300)
                page.focus("#panel-search-input-top")
                page.evaluate("""() => {
                  const box = document.getElementById('panel-search-results-top');
                  box.innerHTML = '<a class="side-search-hit" href="#"><span class="side-search-label">پلن</span></a>'.repeat(40);
                  box.hidden = false;
                }""")
                drag(page, 200, 600, 300)
                page_moved = page.evaluate("() => scrollY")
                results = page.evaluate("() => document.getElementById('panel-search-results-top').getBoundingClientRect()")
                drag(page, 200, int(results["top"] + 150), 100)
                results_moved = page.evaluate("() => document.getElementById('panel-search-results-top').scrollTop")
                page.evaluate("() => document.activeElement.blur()")
                drag(page, 200, 600, 300)
                page_after = page.evaluate("() => scrollY")
            finally:
                browser.close()
        self.assertEqual(page_moved, 0, "the page under the open search holds still")
        self.assertGreater(results_moved, 0, "the results list scrolls itself")
        self.assertGreater(page_after, 0, "with the search closed the page scrolls again")


if __name__ == "__main__":
    unittest.main()
