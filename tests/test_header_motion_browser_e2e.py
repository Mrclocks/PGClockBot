"""REAL browser E2E: the phone header and the bottom bar keep still and keep their glass while things move.

- While the header search has the keyboard, the page holds still and only the results list scrolls: following the
  page's scroll from script lagged a frame behind on iOS, so the open search shook and then settled.
- Through a page transition the bottom bar keeps its live blur from the first frame to the last (pictured with its
  blur stripped it showed a solid colour, then turned see-through), and afterwards it is unnamed and back at the
  bottom of the screen: named for good, iOS Safari could leave it halfway up the page until a reload.

The pages are the real settings template with the stylesheets read from disk and header-motion.js; the page
transition runs between two such pages served by a small local server (cross-document view transitions need an
origin).
"""

from __future__ import annotations

import base64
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
STRIPES = ('body::after{content:"";position:fixed;inset:0;z-index:1;pointer-events:none;'
           'background:repeating-linear-gradient(90deg,#000 0 6px,#fff 6px 12px)}')

# Along a short row inside the bottom bar: the spread (brightest minus darkest), large when hard stripes behind it show
# through and about zero when the glass blurs them, the mean, which tells live glass over the stripes (their blurred
# grey through the tint) from a solid stand-in colour, and where the bar is.
BAR_SPREAD = """async (src) => {
  const img = new Image();
  img.src = src;
  await img.decode();
  const canvas = document.createElement('canvas');
  canvas.width = img.width;
  canvas.height = img.height;
  const ctx = canvas.getContext('2d');
  ctx.drawImage(img, 0, 0);
  const bar = document.querySelector('.bottom-dock-bar').getBoundingClientRect();
  const row = ctx.getImageData(Math.round(bar.left + 20), Math.round(bar.top + 4), 30, 1).data;
  let lo = 255, hi = 0, sum = 0;
  for (let i = 0; i < row.length; i += 4) { lo = Math.min(lo, row[i]); hi = Math.max(hi, row[i]); sum += row[i]; }
  return {
    spread: hi - lo, mean: Math.round(sum / (row.length / 4)), bottom: Math.round(bar.bottom), screen: innerHeight,
    name: getComputedStyle(document.querySelector('.bottom-dock-bar')).viewTransitionName,
    reseating: document.documentElement.classList.contains('dock-reseat'),
  };
}"""
# Freezes a page transition at sessionStorage.freezeT (ms) as soon as the new page shows it.
FREEZE = """() => {
  addEventListener('pagereveal', (event) => {
    const at = sessionStorage.getItem('freezeT');
    if (!event.viewTransition || at === null) return;
    event.viewTransition.ready.then(() => {
      document.getAnimations().forEach((a) => { a.pause(); a.currentTime = Number(at); });
      document.title = 'FROZEN';
    });
  });
}"""
# Counts in sessionStorage how often the bar is set afresh (the class header-motion.js puts on <html> for a frame).
COUNT_RESEATS = """() => {
  // The init script can run before <html> exists, so the whole document is watched.
  new MutationObserver((records) => {
    if (!records.some((r) => r.target === document.documentElement && r.target.classList.contains('dock-reseat'))) return;
    sessionStorage.setItem('reseats', String(Number(sessionStorage.getItem('reseats') || 0) + 1));
  }).observe(document, { subtree: true, attributes: true, attributeFilter: ['class'] });
}"""
CLICK = """(href) => { const a = Object.assign(document.createElement('a'), { href }); document.body.append(a); a.click(); }"""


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

    def test_the_bottom_bar_keeps_its_glass_and_its_place_through_a_page_transition(self) -> None:
        html = _html(script_src="/static/header-motion.js", extra_css=STRIPES)
        with _Server(html) as server, self._sync_playwright() as playwright:
            browser = _launch(playwright)
            try:
                context = browser.new_context(viewport=PHONE, is_mobile=True, has_touch=True, device_scale_factor=1)
                context.add_init_script(f"({FREEZE})()")
                context.add_init_script(f"({COUNT_RESEATS})()")
                page = context.new_page()
                base = f"http://127.0.0.1:{server.port}"
                page.goto(f"{base}/one")
                page.wait_for_timeout(400)
                before = page.evaluate(BAR_SPREAD, "data:image/png;base64," + base64.b64encode(page.screenshot()).decode())
                spreads = {}
                for at in (0, 40, 200):
                    page.evaluate("(t) => sessionStorage.setItem('freezeT', t)", at)
                    page.evaluate(CLICK, "/two" if at != 40 else "/one")
                    page.wait_for_function("() => document.title === 'FROZEN'", timeout=8000)
                    page.wait_for_timeout(100)
                    shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
                    spreads[at] = page.evaluate(BAR_SPREAD, shot)
                    page.evaluate("() => sessionStorage.removeItem('freezeT')")
                page.evaluate(CLICK, "/one")
                page.wait_for_timeout(1200)
                # Leave from a scrolled page, where a bar pictured on its own could be left where the page was.
                page.evaluate("() => scrollTo(0, 400)")
                page.wait_for_timeout(200)
                page.evaluate("() => sessionStorage.setItem('reseats', '0')")
                page.evaluate(CLICK, "/two")
                page.wait_for_timeout(1200)
                live = page.evaluate(BAR_SPREAD, "data:image/png;base64," + base64.b64encode(page.screenshot()).decode())
                reseats = page.evaluate("() => Number(sessionStorage.getItem('reseats'))")
            finally:
                browser.close()
        self.assertLess(live["spread"], 8, "the live bar blurs the stripes")
        self.assertEqual(reseats, 1, "once the transition ends the bar is set afresh, once")
        for state in (before, live):
            self.assertEqual(state["name"], "none", "at rest the bar is not named")
            self.assertFalse(state["reseating"], "the bar is set afresh for one frame only")
        self.assertEqual(live["bottom"], before["bottom"], "after the transition the bar is back at the bottom")
        self.assertGreater(live["bottom"], live["screen"] * 0.85, "the bar sits at the bottom of the screen")
        for at, got in spreads.items():
            self.assertEqual(got["name"], "dock-bar", f"{at}ms in: the bar is pictured on its own layer")
            self.assertLess(got["spread"], 8, f"{at}ms in: the bar still blurs the stripes ({spreads}, live {live})")
            self.assertLessEqual(abs(got["mean"] - live["mean"]), 6,
                                 f"{at}ms in: the bar looks like the live glass, not a stand-in ({spreads}, live {live})")
            self.assertEqual(got["bottom"], before["bottom"], f"{at}ms in: the bar holds still ({spreads})")


if __name__ == "__main__":
    unittest.main()
