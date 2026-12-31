"""REAL browser E2E: the closed folds, the box a choice opens, a button alone in its card and a long payment method keep
the measures of DESIGN_SYSTEM.md §3 and §7, and the UI audit itself reports each of them when it is broken."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from tests import test_row_spacing_browser_e2e as rows

AUDIT = Path(__file__).resolve().parents[1] / "scripts" / "ui_audit_page.cjs"
PAGE = """{% from "_ds.html" import ds_sec %}{% from "_settings_hub.html" import area_section_rows %}
<!doctype html><html lang="fa" dir="rtl" data-theme="light"><head><meta charset="utf-8" />
<meta name="viewport" content="width=device-width" />
{% for sheet in sheets %}<link rel="stylesheet" href="{{ sheet }}" />{% endfor %}</head>
<body><main class="main" id="main"><div class="main-body"><div class="ds ds-settings">
<details class="ds-fold" id="one-line"><summary><div class="edit-section-head"><h3>تمدید</h3></div></summary></details>
<details class="ds-fold" id="two-lines"><summary><div class="edit-section-head"><h3>اتصال پاسارگارد</h3>
<p class="muted">گروه‌ها و نقش و صفحه‌هایی که نماینده در پاسارگارد می‌بیند و هر چیزی که در یک خط جا نمی‌شود</p></div></summary></details>
{% call ds_sec('') %}
<div class="form-field" id="days"><div class="ds-chips" id="chips" role="radiogroup" data-ds-choice data-ds-target="#days-value" data-ds-other-field="#days-box">
<button type="button" role="radio" data-value="30">۳۰ روز</button>
<button type="button" role="radio" data-ds-other>دلخواه</button></div>
<span class="ds-unit" id="days-box" hidden><input id="days-value" type="number" value="30" required><span class="ds-unit-label">روز</span></span></div>
<label class="form-field" id="after">نام<input></label>
{% endcall %}
<section class="edit-section"><div class="actions" id="alone"><a class="btn btn-ghost" href="#">تغییر پلن</a></div></section>
{{ area_section_rows([{'href': '#', 'icon': 'card', 'label': 'پرداخت', 'description': 'کارت و درگاه'}]) }}
<div class="card" id="pay"><div class="ds-grid-2"><label class="form-field">مبلغ<input></label>
<label class="form-field">روش پرداخت<select><option>کارت به کارت با تأیید خودکار و رسید پیامکی بانک</option></select></label></div>
<div class="ds-grid-2"><label class="form-field">مبلغ<input></label><label class="form-field">روش پرداخت
<span class="ui-select"><button type="button" class="ui-select-toggle"><span class="ui-select-label">کارت به کارت با تأیید خودکار</span></button></span></label></div></div>
</div></div></main>{% for name in ('fa-number', 'panel-ds') %}<script src="{{ facts.replace('fact-icons', name) }}"></script>{% endfor %}</body></html>"""
RULES = {"FOLD", "ALONE", "OPENED", "NOTE", "MIDDLE"}


class SectionRuleTests(unittest.TestCase):
    setUp, open = rows.RowSpacingTests.setUp, rows.RowSpacingTests.open

    def broken_rules(self, page: object) -> set[str]:
        source = json.dumps(AUDIT.read_text(encoding="utf-8"))
        found = page.evaluate(f"""() => {{ const module = {{ exports: {{}} }}; new Function('module', {source})(module);
          return module.exports.measureLayout(); }}""")
        return {item["rule"] for item in found} & RULES

    def test_the_sections_keep_their_measures_on_every_phone(self) -> None:
        for width in (320, 390, 820):
            with self.subTest(width=width):
                self.assertEqual(self.broken_rules(self.open(PAGE, width)), set())

    def test_the_audit_reports_each_broken_measure(self) -> None:
        for rule, css in (
            ("FOLD", "#two-lines > summary { min-height: 96px !important; }"),
            ("ALONE", "#alone > .btn { flex: 0 0 auto !important; width: auto !important; }"),
            ("OPENED", "#days-box { margin-top: 0 !important; }"),
            ("NOTE", ".hub-desc { font-size: 0; }"),
        ):
            with self.subTest(rule=rule):
                page = self.open(PAGE, 390)
                page.add_style_tag(content=css)
                if rule == "NOTE":
                    page.evaluate("document.querySelector('.hub-desc').remove()")
                self.assertEqual(self.broken_rules(page), {rule})

    def test_the_own_number_box_opens_empty_one_row_below_and_stays_while_typing(self) -> None:
        page = self.open(PAGE, 390)
        page.click("[data-ds-other]")
        field = page.locator("#days-value")
        self.assertEqual(field.input_value(), "")
        gaps = page.evaluate("""() => { const box = (id) => document.getElementById(id).getBoundingClientRect();
          return [box('days-box').top - box('chips').bottom, box('after').top - box('days-box').bottom]; }""")
        for gap in gaps:
            self.assertAlmostEqual(gap, 16, delta=1)
        field.press_sequentially("300")
        self.assertTrue(field.is_visible())
        self.assertEqual(field.input_value(), "300")

    def test_a_long_choice_stays_inside_its_card(self) -> None:
        for width in (320, 390):
            page = self.open(PAGE, width)
            card, *fields = (page.locator(css).bounding_box() for css in ("#pay", "#pay select", "#pay .ui-select"))
            for field in fields:
                with self.subTest(width=width, field=field):
                    self.assertGreaterEqual(field["x"], card["x"] + 15)


if __name__ == "__main__":
    unittest.main()
