"""Narrow phones: a window's buttons keep their whole label, a card its padding, and a coloured tag stays readable."""

from __future__ import annotations

import unittest

from tests.test_ui_polish_browser_e2e import _launch, _Pages

STYLES = "".join(f'<link rel="stylesheet" href="/static/{name}.css">'
                 for name in ("fonts", "panel", "panel-ds", "panel-nav-modes", "panel-look"))
PAGE = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="THEME"><meta charset="utf-8">
<meta name="viewport" content="width=device-width">{STYLES}<body><main class="main ds" id="main">
<section class="card settings-card" id="card"><h2>امنیت</h2></section>
<span class="badge badge-risk-tag" id="tag">ریسک بالا</span>
<div class="wallet-adjust-modes" id="modes"><button class="wallet-mode-btn wallet-mode-btn--debit">
<svg class="btn-ico" width="18" height="18"></svg><span class="wallet-mode-label" id="mode">کاهش</span></button>
<button class="wallet-mode-btn wallet-mode-btn--credit"><svg class="btn-ico" width="18" height="18"></svg><span class="wallet-mode-label">افزایش</span></button></div></main>
<div class="ui-modal ds open" id="modal"><div class="ui-modal-panel"><div class="ui-modal-sticky-save ds-foot"><div class="ds-foot-btns" id="foot">
<button class="btn">ساخت دسته</button><button class="btn btn-ghost">انصراف از ویرایش</button></div></div></div></div></body></html>"""
LOOK = """() => {
  document.getElementById('tag').style.setProperty('--tag-color', '#ef4444');
  document.getElementById('modes').style.width = '204px'; // what the user's edit window leaves for them at 320
  const pen = document.createElement('canvas').getContext('2d');
  const rgba = (colour) => { pen.clearRect(0, 0, 1, 1); pen.fillStyle = colour; pen.fillRect(0, 0, 1, 1); return [...pen.getImageData(0, 0, 1, 1).data]; };
  const over = (top, base) => [0, 1, 2].map((i) => top[i] * top[3] / 255 + base[i] * (1 - top[3] / 255)).concat(255);
  const light = (c) => [0.2126, 0.7152, 0.0722].reduce((sum, part, i) => { const v = c[i] / 255;
    return sum + part * (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4); }, 0);
  const contrast = (id) => { const el = document.getElementById(id), layers = [];
    for (let node = el; node; node = node.parentElement) layers.unshift(rgba(getComputedStyle(node).backgroundColor));
    const base = layers.reduce((under, layer) => over(layer, under)), [a, b] = [light(base), light(rgba(getComputedStyle(el).color))];
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05); };
  return { pad: getComputedStyle(document.getElementById('card')).paddingInlineStart,
    cut: [...document.querySelectorAll('#foot .btn, #modes button')].filter((el) => { const range = document.createRange();
      range.selectNodeContents(el.querySelector('span') || el); const lines = new Set([...range.getClientRects()].map((r) => Math.round(r.top)));
      return el.scrollWidth > el.clientWidth || lines.size > 1; }).map((el) => el.textContent.trim()),
    out: document.getElementById('foot').scrollWidth - document.getElementById('foot').clientWidth,
    contrast: Math.min(contrast('tag'), contrast('mode')) };
}"""


class NarrowControlTests(unittest.TestCase):
    def test_labels_padding_and_tag_contrast_hold_from_320_up(self) -> None:
        from playwright.sync_api import sync_playwright

        server = _Pages({f"/{theme}": PAGE.replace("THEME", theme) for theme in ("light", "dark")})
        server.start()
        self.addCleanup(server.stop)
        with sync_playwright() as driver:
            browser = _launch(driver)
            for theme in ("light", "dark"):
                for width in (320, 390, 1280):
                    page = browser.new_page(viewport={"width": width, "height": 780}, reduced_motion="reduce")
                    page.goto(f"http://127.0.0.1:{server.port}/{theme}")
                    look = page.evaluate(LOOK)
                    with self.subTest(theme=theme, width=width):
                        self.assertEqual((look["pad"], look["cut"], look["out"]), ("16px", [], 0))
                        self.assertGreaterEqual(look["contrast"], 4.5)
                    page.close()
            browser.close()


if __name__ == "__main__":
    unittest.main()
