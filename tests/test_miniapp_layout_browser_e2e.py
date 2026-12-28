"""The Mini App on a narrow phone: section rows of one height, values and chevrons on one edge, a price that never squeezes the plan's name,
and a bottom bar whose text stays readable over whatever slides under it."""

from __future__ import annotations

import base64
import unittest

from tests.test_floating_header_browser_e2e import READABLE, READS
from tests.test_ui_polish_browser_e2e import _launch, _Pages

LABELS = ("خرید سرویس تازه", "آموزش اتصال", "اشتراک نمایندگی", "متن‌ها و منوی ربات")
PLAN = "پلن ویژهٔ سه‌ماههٔ خانوادگی"
CHEVRON = '<svg width="16" height="16"></svg>'
SECTIONS = "".join(f'<button class="list-row has-tile"><span class="row-icon"></span><span class="row-text"><span class="row-title">'
                   f"{label}</span></span>{CHEVRON}</button>" for label in LABELS)
FACTS = f"""<button class="list-row is-fact"><span class="row-text"><span class="row-title">کیف پول</span></span><span class="row-end">
<span class="row-value"><bdi>۱۲٬۵۰۰٬۰۰۰</bdi>&nbsp;<small>تومان</small></span></span>{CHEVRON}</button>
<button class="list-row is-two"><span class="row-text"><span class="row-title">سرویس گوشی دختر بزرگم در دانشگاه</span>
<span class="row-sub">۱۲۸٫۵ گیگ مانده از ۲۵۶</span></span><span class="row-end"><span class="row-value">بدون پایان</span></span>{CHEVRON}</button>"""
PEOPLE = "".join(f'''<button class="list-row is-two"><span class="row-text"><span class="row-name"><span class="row-title">{name}</span><span class="row-tags">
<span class="person-tag is-ok">مطمئن</span><span class="person-tag is-trust">۷۰</span></span></span><span class="row-sub">۱۴۰۵/۱۰/۰۱ · خرید سرویس</span></span>
<span class="row-end"><span class="row-value"><bdi>۱۲٬۵۰۰٬۰۰۰</bdi>&nbsp;<small>تومان</small></span></span>{CHEVRON}</button>''' for name in ("Sara", "سیدمحمدامین حسینی‌نژاد"))
PAGE = f"""<!doctype html><html lang="fa" dir="rtl" data-theme="THEME"><meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/fonts.css"><link rel="stylesheet" href="/static/miniapp.css"><body>
<main class="view"><div class="card list-card" id="sections">{SECTIONS}</div><div class="card list-card" id="facts">{FACTS}</div>
<div class="card list-card" id="people">{PEOPLE}</div><div class="plan-cards"><label class="plan-card is-selected"><input type="radio"><span class="plan-meta"><strong>{PLAN}</strong>
<span class="muted sm">۳۰ روز، ۳۰ گیگ</span></span><span class="plan-price"><s><bdi>۱۵۰٬۰۰۰ تومان</bdi></s> <b><bdi>۱۲۷٬۵۰۰ تومان</bdi></b>
<div class="muted">تخفیف تا ۱۴۰۵/۱۰/۵، ۹:۲۱</div></span></label></div><div class="plan-list">
<button class="plan-option"><span class="plan-meta"><strong>{PLAN}</strong></span><span class="plan-price">۳۹۰٬۰۰۰</span>{CHEVRON}</button></div>
<div class="tiles">{"".join(f'<button class="tile"><span class="row-icon"></span><span>{label}</span></button>' for label in ("رسیدها", "پشتیبانی", "گزارش", "فروشگاه"))}</div>
<div class="pay-bar"><span class="pay-sum"><span>قابل پرداخت</span><strong><bdi>۱۲٬۵۰۰٬۰۰۰</bdi>&nbsp;<small>تومان</small></strong></span>
<button class="btn">ادامهٔ خرید{CHEVRON}</button></div></main>
<nav class="tabbar" id="bar"></nav></body></html>"""
WINDOW = """<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<link rel="stylesheet" href="/static/miniapp.css"><body><div class="sheet"><section class="sheet-panel"><header class="sheet-head"><h2>پنجره</h2></header>
<div class="sheet-body"><div class="who"><h3 class="who-name">نام</h3></div><section class="group"><div class="card">یک</div></section>
<section class="group"><h2 class="group-title">بخش</h2><div class="card">دو</div></section><div class="btn-row"><button class="btn">ذخیره</button></div></div>
</section></div></body></html>"""
GAPS = """() => { const rect = (el) => el.getBoundingClientRect(), parts = [...document.querySelector('.sheet-body').children];
  return [rect(parts[0]).top - rect(document.querySelector('.sheet-head')).bottom,
          ...parts.slice(1).map((el, i) => rect(el).top - rect(parts[i]).bottom)].map(Math.round); }"""
LOOK = """() => {
  const rect = (el) => el.getBoundingClientRect(), lines = (el) => { const range = document.createRange(); range.selectNodeContents(el);
    return new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size; };
  const labels = [...document.querySelectorAll('#sections .row-title')], rows = [...document.querySelectorAll('#sections .list-row')];
  const facts = [...document.querySelectorAll('#facts .list-row')];
  const beside = (el) => rect(el.querySelector('svg')).top < rect(el.querySelector('strong')).bottom;
  const row = document.querySelector('.plan-card'), bar = document.querySelector('.pay-bar');
  return { cut: labels.filter((el) => el.scrollWidth > el.clientWidth || lines(el) > 1).map((el) => el.textContent),
           sizes: [...new Set(rows.map((el) => Math.round(rect(el).height)))],
           apart: facts.every((el) => rect(el.querySelector('.row-end')).right <= rect(el.querySelector('.row-text')).left),
           value: facts.map((el) => lines(el.querySelector('.row-value > *') || el.querySelector('.row-value'))),
           ends: [...new Set([...rows, ...facts].map((el) => Math.round(rect(el.querySelector('svg')).left)))].length,
           chevron: beside(document.querySelector('button.plan-option')),
           name: lines(row.querySelector('strong')), page: document.documentElement.scrollWidth - innerWidth,
           tiles: [...document.querySelectorAll('.tile > span:last-child')].filter((el) => el.scrollWidth > el.clientWidth).length,
           pay: rect(bar.querySelector('.btn')).right <= rect(bar.querySelector('strong')).left,
           price: rect(row.querySelector('.plan-price')).left >= rect(row).left };
}"""
# A tag beside a name is whole inside its line or on the line that is cut away, never half of it.
TAGS = """() => [...document.querySelectorAll('#people .list-row')].map((row) => {
  const box = row.querySelector('.row-tags').getBoundingClientRect(), value = row.querySelector('.row-end').getBoundingClientRect();
  const shown = [...row.querySelectorAll('.person-tag')].map((el) => el.getBoundingClientRect()).filter((r) => r.width && r.top < box.bottom);
  return { height: Math.round(row.getBoundingClientRect().height), shown: shown.length,
           whole: shown.every((r) => r.left >= box.left - 0.5 && r.height === 22 && r.left >= value.right) };
})"""
SLAB = """() => { const slab = document.createElement('div');
  slab.style.cssText = 'position:fixed;inset:auto 0 0 0;height:140px;background:#0071e3;z-index:1'; document.body.append(slab); }"""


class MiniAppLayoutTests(unittest.TestCase):
    def setUp(self) -> None:
        from playwright.sync_api import sync_playwright

        self.server = _Pages({f"/{theme}": PAGE.replace("THEME", theme) for theme in ("light", "dark")} | {"/window": WINDOW})
        self.server.start()
        self.addCleanup(self.server.stop)
        driver = sync_playwright()
        self.browser = _launch(driver.__enter__())
        self.addCleanup(driver.__exit__, None, None, None)
        self.addCleanup(self.browser.close)

    def open(self, theme: str, width: int):
        page = self.browser.new_page(viewport={"width": width, "height": 780}, reduced_motion="reduce")
        page.goto(f"http://127.0.0.1:{self.server.port}/{theme}")
        page.evaluate("() => Promise.all([400, 600, 700].map((weight) => document.fonts.load(`${weight} 12px Vazirmatn`)))")
        return page

    def test_rows_keep_one_height_and_one_edge_and_a_plan_keeps_its_name(self) -> None:
        for width in (320, 360, 390, 430):
            with self.subTest(width=width):
                look = self.open("light", width).evaluate(LOOK)
                self.assertEqual((look["cut"], look["sizes"], look["page"], look["price"]), ([], [60], 0, True))
                self.assertEqual((look["tiles"], look["pay"]), (0, True))
                self.assertEqual((look["apart"], look["value"], look["ends"], look["chevron"]), (True, [1, 1], 1, True))
                if width == 320:
                    self.assertEqual(look["name"], 1)

    def test_the_parts_of_a_window_stand_apart_like_the_cards_of_a_page(self) -> None:
        for width in (320, 390, 1280):
            with self.subTest(width=width):
                self.assertEqual(self.open("window", width).evaluate(GAPS), [16, 20, 20, 20])

    def test_a_tag_beside_a_long_name_is_whole_or_not_there(self) -> None:
        for width in (320, 390):
            for row in self.open("light", width).evaluate(TAGS):
                with self.subTest(width=width, row=row):
                    self.assertEqual((row["height"], row["whole"]), (69, True))
                    self.assertGreaterEqual(row["shown"], 1)

    def test_text_on_the_bar_stays_readable_over_a_solid_button(self) -> None:
        for theme in ("light", "dark"):
            page = self.open(theme, 390)
            page.evaluate(SLAB)
            shot = "data:image/png;base64," + base64.b64encode(page.screenshot()).decode()
            with self.subTest(theme=theme):
                self.assertGreaterEqual(page.evaluate(READS, [shot, "#bar"]), READABLE)


if __name__ == "__main__":
    unittest.main()
