"""The Mini App's lucky wheel measured in Chromium with every stylesheet the page loads: the hub sits on the wheel's centre."""

from __future__ import annotations

import unittest

from tests.test_ui_polish_browser_e2e import _launch, _Pages

SCRIPTS = ("miniapp/core.js", "fact-icons.js", "miniapp/rows.js", "wheel-face.js", "bank-names.js", "miniapp/render.js")
PAGE = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="dark"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/fonts.css"><link rel="stylesheet" href="/static/shapes.css"><link rel="stylesheet" href="/static/miniapp.css"></head>
<body><main class="ma-root"><div class="view" id="view"></div></main>{"".join(f'<script src="/static/{name}"></script>' for name in SCRIPTS)}</body></html>"""
MEASURE = """async (ready) => {
  const labels = ['تخفیف 10%', '10 گیگ حجم', '200 امتیاز', '100,000 اعتبار', 'کیف پول 50,000', 'پشتیبانی شش‌ماهه', 'تخفیف 20%', 'سرویس یک‌ماههٔ ویژه'];
  document.getElementById('view').innerHTML = PGMini.render.wheelCardHtml({ wheel: { enabled: true, can_spin: ready, points: 0, spin_cost: 100 },
    segments: labels.map((label, i) => ({ id: i + 1, label, empty: false })), prizes: labels }, { titled: false });
  await document.fonts.ready;
  const box = (sel) => document.querySelector(sel).getBoundingClientRect(), hub = box('.wheel-hub'), stage = box('.wheel-stage');
  const middle = (r) => [r.left + r.width / 2, r.top + r.height / 2], [hx, hy] = middle(hub), [sx, sy] = middle(stage);
  // Each name lies along the radius: half its length either side of where it is placed, in the disc's 200 units.
  const spans = [...document.querySelectorAll('.wheel-label')].map((el) => {
    const half = el.getComputedTextLength() / 2, at = Math.abs(el.transform.baseVal.getItem(1).matrix.e);
    return [at - half, at + half]; });
  return { off: [Math.abs(hx - sx), Math.abs(hy - sy)], round: Math.abs(hub.width - hub.height), wide: document.documentElement.scrollWidth - innerWidth,
           inner: Math.min(...spans.map((s) => s[0])), outer: Math.max(...spans.map((s) => s[1])), hub: hub.width / stage.width * 100 };
}"""


class MiniAppWheelTests(unittest.TestCase):
    def test_the_hub_is_on_the_centre_and_no_name_runs_under_it_or_over_the_rim(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        server = _Pages({"/wheel": PAGE})
        server.start()
        self.addCleanup(server.stop)
        with sync_playwright() as driver:
            browser = _launch(driver)
            for width in (320, 390, 820):
                page = browser.new_page(viewport={"width": width, "height": 844}, reduced_motion="reduce")
                page.goto(f"http://127.0.0.1:{server.port}/wheel")
                for ready in (True, False):
                    with self.subTest(width=width, ready=ready):
                        got = page.evaluate(MEASURE, ready)
                        self.assertLess(max(got["off"]), 0.6)
                        self.assertLess(got["round"], 0.6)
                        self.assertEqual(got["wide"], 0)
                        self.assertGreaterEqual(got["inner"], got["hub"])
                        self.assertLessEqual(got["outer"], 90)
                page.close()
            browser.close()


if __name__ == "__main__":
    unittest.main()
