"""The UI audit's measurements: a page that keeps the design rules is clean, and each planted defect is reported."""

from __future__ import annotations

import unittest
from pathlib import Path
from urllib.parse import quote

from tests.test_ui_polish_browser_e2e import _launch

MEASURES = (Path(__file__).resolve().parent.parent / "scripts/ui_audit_page.cjs").read_text(encoding="utf-8")
STYLES = """
* { box-sizing: border-box; margin: 0; }
body { font: 15px/1.6 sans-serif; background: #f2f2f7; color: #000; }
#main { display: flex; flex-direction: column; gap: 20px; padding: 16px; }
.card { display: flex; flex-direction: column; gap: 16px; padding: 16px; border-radius: 28px; background: #fff; }
.row { display: flex; gap: 8px; }
.btn { display: inline-flex; align-items: center; justify-content: center; height: 46px; padding: 0 16px; border: 0; flex: 0 0 auto;
  border-radius: 999px; font: 600 15px/1 sans-serif; white-space: nowrap; background: #0071e3; color: #fff; }
input { width: 100%; height: 46px; padding: 0 16px; border: 0; border-radius: 999px; font: 16px sans-serif; background: #e5e5ea; }
label { flex: 1 1 0; min-width: 0; }
label > input { margin-top: 8px; }
.ui-modal { position: fixed; inset: 0; display: none; }
.ui-modal.open { display: block; background: #fff; }
"""
PAGE = f"""<!doctype html><html lang="fa" dir="rtl"><meta charset="utf-8"><style>{STYLES}</style><body><main id="main">
<section class="card" id="one"><h2 style="font-size:15px">کارت</h2><p id="note" style="color:#6c6c70">توضیح کوتاه</p>
<div class="row" id="row"><button class="btn" id="save">ذخیره</button><button class="btn" id="more">بررسی دوباره</button></div></section>
<section class="card" id="two"><div class="row"><label id="first"><span>نام</span><input value="علی"></label>
<label id="second"><span>مبلغ</span><input value="12"></label></div></section></main>
<div class="ui-modal" id="window"><button class="btn" id="inside">ساخت</button></div></body></html>"""
# One defect each: the rule that must report it, and the script that plants it on the clean page.
LAYOUT_DEFECTS = {
    "SCROLL": "one.style.width = '900px'",
    "FONT": "note.style.fontSize = '14px'",
    "RADIUS": "one.style.borderRadius = '18px'",
    "HEIGHT": "save.style.height = more.style.height = '40px'",
    "ROW": "save.style.height = '34px'",
    "CENTRE": "save.style.paddingBottom = '10px'",
    "GAP": "main.style.gap = '16px'",
    "PAD": "one.style.paddingInline = '12px'",
    "OUTSIDE": "row.style.marginInline = '-24px'; row.style.width = '420px'",
    "NAME": "for (const name of [first, second]) name.lastElementChild.style.marginTop = '-6px'",
    "PAIR": "second.firstElementChild.style.cssText = 'display:block;height:40px'",
    "INK": "save.insertAdjacentHTML('afterend', '<button style=\"height:46px\">بیشتر</button>')",
    "INSET": "second.lastElementChild.style.paddingInline = '4px'",
}
LABEL_DEFECTS = {
    "outside": "save.style.width = '30px'",
    "on two lines": "more.style.cssText = 'width:90px;white-space:normal;line-height:1.4'",
    "broken inside a word": "save.style.cssText = 'width:48px;padding:0 10px;overflow-wrap:anywhere;white-space:normal'",
}


class UiAuditMeasureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise unittest.SkipTest(f"playwright not installed: {exc}") from exc
        cls.driver = sync_playwright().start()
        cls.addClassCleanup(cls.driver.stop)
        cls.browser = _launch(cls.driver)
        cls.addClassCleanup(cls.browser.close)

    def _found(self, plant: str = "", measure: str = "measureLayout") -> list[dict[str, str]]:
        page = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(page.close)
        page.set_content(PAGE)
        page.evaluate("(plant) => { const main = document.getElementById('main'); new Function('main', plant)(main); }", plant)
        return page.evaluate(f"() => {{ const module = {{}}; {MEASURES}\n return {measure}(); }}")

    def test_a_page_that_keeps_the_rules_is_clean(self) -> None:
        self.assertEqual(self._found(), [])
        self.assertEqual(self._found(measure="measureContrast"), [])

    def test_each_planted_defect_is_reported_by_its_rule(self) -> None:
        for rule, plant in LAYOUT_DEFECTS.items():
            with self.subTest(rule=rule):
                self.assertIn(rule, {found["rule"] for found in self._found(plant)})

    def test_a_label_that_spills_wraps_or_breaks_is_reported(self) -> None:
        for words, plant in LABEL_DEFECTS.items():
            with self.subTest(label=words):
                self.assertTrue([found for found in self._found(plant) if found["rule"] == "LABEL" and words in found["text"]])

    def test_pale_text_is_reported_against_what_is_really_behind_it(self) -> None:
        pale = self._found("note.style.color = '#aeaeb2'", "measureContrast")
        self.assertEqual([found["rule"] for found in pale], ["CONTRAST"])
        self.assertEqual(self._found("note.style.color = '#aeaeb2'; one.style.background = '#1c1c1e'; one.style.color = '#fff'", "measureContrast"), [])

    def test_a_control_that_is_off_keeps_words_that_can_be_read(self) -> None:
        plant = ("note.insertAdjacentHTML('afterend', '<button class=\"btn\" disabled style=\"background:#d8d9e2;color:%s;opacity:%s\">پیش‌فرض</button>')")
        faded = self._found(plant % ("#545564", "0.45"), "measureContrast")
        self.assertIn("CONTRAST", {found["rule"] for found in faded})
        self.assertIn("off", " ".join(found["text"] for found in faded))
        self.assertEqual(self._found(plant % ("#545564", "0.8"), "measureContrast"), [])

    def test_a_line_or_a_quiet_button_that_melts_into_its_ground_is_reported(self) -> None:
        line = "note.insertAdjacentHTML('afterend', '<div style=\"border-top:1px solid %s;height:40px;width:200px\"></div>')"
        button = "note.insertAdjacentHTML('afterend', '<button class=\"btn\" style=\"background:%s;color:#16171b\">ویرایش</button>')"
        for plant, pale, clear in ((line, "#f4f4f6", "#d4d5e2"), (button, "#f6f6f8", "#dcdde8")):
            with self.subTest(plant=plant[40:60]):
                self.assertEqual([found["rule"] for found in self._found(plant % pale, "measureContrast")], ["FAINT"])
                self.assertEqual(self._found(plant % clear, "measureContrast"), [])

    def test_a_choice_and_a_search_field_that_melt_into_a_white_card_are_reported(self) -> None:
        for thing in ('<label class=\\"ui-switch-chip\\" style=\\"background:%s\\">vless</label>',
                      '<label class=\\"search-bar-field\\"><input style=\\"background:%s;height:46px;border:0\\"></label>'):
            plant = 'note.insertAdjacentHTML("afterend", "' + thing + '")'
            with self.subTest(thing=thing[:35]):
                self.assertEqual([found["rule"] for found in self._found(plant % "#fafafb", "measureContrast")], ["FAINT"])
                self.assertEqual(self._found(plant % "#dcdde8", "measureContrast"), [])

    def test_a_red_button_that_is_off_and_still_red_is_reported(self) -> None:
        plant = ("note.insertAdjacentHTML('afterend', '<button class=\"btn btn-danger\" %s style=\"background:#dcdde8;color:%s\">حذف</button>')")
        self.assertIn("OFF", {found["rule"] for found in self._found(plant % ("disabled", "#a30f20"), "measureContrast")})
        self.assertEqual(self._found(plant % ("disabled", "#545564"), "measureContrast"), [])
        self.assertEqual(self._found(plant % ("", "#a30f20"), "measureContrast"), [])

    def test_a_second_line_or_a_white_one_at_an_edge_is_reported(self) -> None:
        plant = "note.style.boxShadow = '%s'"
        for shadow, rules in (("inset 0 -1px 0 rgb(200, 200, 210)", []), ("inset 0 -1px 0 rgba(255, 255, 255, 0.9)", ["DOUBLE"]),
                              ("inset 0 -1px 0 rgb(200, 200, 210), 0 1px 0 rgb(180, 180, 190)", ["DOUBLE"]),
                              ("inset 1px 1px 0.5px -0.5px rgb(255, 255, 255), 0 4px 20px rgb(0, 0, 0)", [])):
            with self.subTest(shadow=shadow):
                self.assertEqual([found["rule"] for found in self._found(plant % shadow, "measureContrast")], rules)

    def test_the_button_at_the_foot_of_a_box_is_measured_as_a_button_not_as_a_row(self) -> None:
        box = "note.insertAdjacentHTML('afterend', '<div class=\"card-rows\"><form class=\"%s\"><button class=\"btn\" style=\"height:%dpx\">تمدید</button></form></div>')"
        self.assertNotIn("HEIGHT", {found["rule"] for found in self._found(box % ("card-row-act", 46))})
        self.assertIn("HEIGHT", {found["rule"] for found in self._found(box % ("card-row-act", 40))})
        self.assertIn("HEIGHT", {found["rule"] for found in self._found(box % ("card-row", 46))})

    def test_an_open_window_is_what_is_measured(self) -> None:
        behind = "note.style.fontSize = '14px'; document.getElementById('window').classList.add('open');"
        self.assertEqual(self._found(behind), [])
        self.assertEqual({found["rule"] for found in self._found(behind + "inside.style.height = '40px'")}, {"HEIGHT"})

    def test_a_window_whose_content_touches_the_line_under_its_title_is_reported(self) -> None:
        window = ("const box = document.getElementById('window'); box.classList.add('open'); box.innerHTML = '<div class=\"ui-modal-panel\">"
                  "<div class=\"ui-modal-head\" style=\"height:58px\"><h2 style=\"font-size:17px\">لینک</h2></div>"
                  "<div style=\"padding-top:%dpx\"><p>متن</p></div></div>';")
        self.assertEqual([found["rule"] for found in self._found(window % 0)], ["HEAD"])
        self.assertEqual(self._found(window % 16), [])

    def test_a_menu_with_one_action_is_reported_whatever_the_action_does(self) -> None:
        menu = "note.insertAdjacentHTML('afterend', '<div class=\"card-rows\" data-page-more-rows>%s</div>')"
        rows = {name: f'<button class=\\"btn{cls}\\" style=\\"height:48px\\">گزینه</button>'.replace('\\\\"', '"')
                for name, cls in (("plain", ""), ("danger", " btn-danger"), ("settings", " page-settings-row"))}
        rules = {name: "MENU" in {found["rule"] for found in self._found(menu % body)} for name, body in (
            ("one", rows["plain"]), ("two", rows["plain"] * 2), ("danger", rows["danger"]),
            ("one and the settings", rows["plain"] + rows["settings"]))}
        self.assertEqual(rules, {"one": True, "two": False, "danger": True, "one and the settings": True})

    def _moved(self, late: str) -> list[dict[str, str]]:
        page = self.browser.new_page(viewport={"width": 390, "height": 844})
        self.addCleanup(page.close)
        page.add_init_script(f"{{ const module = {{}}; {MEASURES}\n watchJumps(); window.jumped = measureJumps; }}")
        page.goto("data:text/html;charset=utf-8," + quote(PAGE))
        page.evaluate("(late) => new Promise((done) => setTimeout(() => { new Function(late)(); setTimeout(done, 200); }, 200))", late)
        return page.evaluate("jumped()")

    def test_a_card_that_comes_late_and_pushes_the_page_is_reported(self) -> None:
        self.assertEqual(self._moved(""), [])
        late = self._moved("one.insertAdjacentHTML('beforebegin', '<section class=\"card\" style=\"height:200px\"></section>')")
        self.assertEqual([found["rule"] for found in late], ["JUMP"])
        # In a place that was kept for it nothing moves.
        self.assertEqual(self._moved("note.textContent = 'توضیح تازه'"), [])


if __name__ == "__main__":
    unittest.main()
