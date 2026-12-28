"""One thing is asked the same way wherever it is asked, and every row of a settings list says what is behind it."""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace

from app.api.app import templates
from app.services import nav_areas
from app.services.representative_settings import SECTIONS

HUB_ROW = re.compile(r'<a class="hub-row".*?</a>', re.S)
SWITCH = re.compile(r'name="(limit_to_groups|allow_pg_panel_access|pg_login_allowed|share_pg_panel_url|can_create_children)"')


def pg_fields(**values: object) -> str:
    source = """{% from "_reseller_plan_pg_fields.html" import reseller_plan_pg_fields %}
    {{ reseller_plan_pg_fields('x', [{'id': 1, 'name': '<b>VIP</b>'}], [], 'hint', 'payg', plan=plan, group_ids=ids) }}"""
    return templates.env.from_string(source).render(**values)


class PasarGuardFieldTests(unittest.TestCase):
    def test_creating_and_editing_a_plan_ask_the_same_things_in_the_same_order(self) -> None:
        saved = SimpleNamespace(pg_role_id=None, billing_mode="fixed", limit_to_groups=False, allow_pg_panel_access=False,
                                pg_login_allowed=True, share_pg_panel_url=False, can_create_children=True, max_children=3)
        create, edit = pg_fields(plan=None, ids=()), pg_fields(plan=saved, ids=("1",))
        self.assertEqual(len(SWITCH.findall(create)), 5)
        self.assertEqual(SWITCH.findall(create), SWITCH.findall(edit))
        self.assertEqual(re.findall(r"<b>|&lt;b&gt;VIP", create), ["&lt;b&gt;VIP"])

    def test_the_edit_page_keeps_the_saved_choices(self) -> None:
        saved = SimpleNamespace(pg_role_id=9, billing_mode="payg", limit_to_groups=False, allow_pg_panel_access=False,
                                pg_login_allowed=True, share_pg_panel_url=False, can_create_children=False, max_children=0)
        html = pg_fields(plan=saved, ids=("1",))
        switched_on = {name for name in SWITCH.findall(html)
                       if re.search(rf'<input(?=[^>]*name="{name}")(?=[^>]*\bchecked\b)[^>]*>', html)}
        self.assertEqual(switched_on, {"pg_login_allowed"})
        self.assertRegex(html, r'<option value="9" selected>')
        self.assertRegex(html, r'<input[^>]*name="group_1"[^>]*checked')


class SettingsRowTests(unittest.TestCase):
    def test_every_representative_section_says_what_is_behind_it(self) -> None:
        self.assertEqual([s.key for s in SECTIONS if not s.description.strip()], [])

    def test_the_lists_of_finance_and_support_describe_every_row(self) -> None:
        flags = dict.fromkeys(("can_finance_settings", "can_receipt_reasons", "can_use_deposits", "can_view_trust",
                               "export_datasets", "can_pending_orders"), True)
        for name, values in (("_finance_settings.html", {**flags, "open_finance_settings": "list"}), ("_support_settings.html", {})):
            rows = HUB_ROW.findall(templates.env.get_template(name).render(**values))
            with self.subTest(page=name):
                self.assertGreater(len(rows), 4)
                self.assertEqual([row for row in rows if not re.search(r'class="hub-desc">[^<\s]', row)], [])

    def test_an_area_off_the_phone_bar_is_described_too(self) -> None:
        for key in (nav_areas.HOME, nav_areas.CUSTOMERS, nav_areas.FINANCE, nav_areas.STORE, nav_areas.PASARGUARD):
            area = SimpleNamespace(key=key, members=(SimpleNamespace(key="a"), SimpleNamespace(key="b")))
            self.assertTrue(nav_areas._area_note(area))
        lone = SimpleNamespace(key=nav_areas.CUSTOMERS, members=(SimpleNamespace(key="tickets"),))
        self.assertNotEqual(nav_areas._area_note(lone), nav_areas._AREA_NOTES[nav_areas.CUSTOMERS])


if __name__ == "__main__":
    unittest.main()
