"""Every list keeps its value, its state and its count line at the same place, with or without the choosing of rows."""

from __future__ import annotations

import asyncio
import re
import unittest
from typing import TYPE_CHECKING

from app.api.app import templates
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness
from tests.test_users_table_browser_e2e import _drive

if TYPE_CHECKING:
    from playwright.sync_api import Page

SOURCE = """{% from "_ds.html" import item_row, item_table %}{% from "macros.html" import list_find, list_select_button, table_select_cell %}
<div class="ds ds-settings">
{% call item_table(['نام', 'نوع', 'هزینه', 'حالت'], '۲ جایزه', 'plain', search=list_find('plain', 'نام')) %}
  {{ item_row('m', 'یک', 'ترافیک', '۱۰۰ امتیاز', false) }}{{ item_row('m', 'دو', 'ترافیک', '۲۰۰ امتیاز', true) }}
{% endcall %}
<div class="card card-flush"><div class="table-wrap"><table class="table-compact table-list-sm li-tap" id="chosen" data-item-list>
  <thead><tr><th class="col-select"></th><th>نام</th><th>شرح</th><th>مانده</th><th>حالت</th><th class="col-actions"></th>
    <th class="li-head" scope="col"><span class="li-count">۲ کاربر</span>{{ list_select_button() }}</th></tr></thead>
  <tbody>
    <tr>{{ table_select_cell(1) }}<td class="li-title"><span>سارا</span></td><td class="li-sub"><span>سفارش ۲</span><span>ماهانه</span></td>
      <td class="li-value">۱۲ روز</td><td class="li-badge"><span class="badge warn">محدود</span></td><td class="col-actions"></td></tr>
    <tr id="alone">{{ table_select_cell(2) }}<td class="li-title"><span>رضا</span></td><td class="li-sub"><span>سفارش ۲</span> <span>ماهانه</span></td>
      <td class="li-value"><span class="li-only"></span><span class="li-hide">۱۴۰۵/۰۱/۰۱</span></td>
      <td class="li-badge"><span class="badge danger">منقضی</span></td><td class="col-actions"></td></tr>
  </tbody></table></div></div>
</div>"""
MEASURE = """() => { const box = (el) => el.getBoundingClientRect();
  const list = (id) => { const table = document.getElementById(id), row = table.tBodies[0].rows[0], count = box(table.querySelector('.li-count'));
    return { value: Math.round(box(row.querySelector('.li-value')).left), rows: Math.round(box(row).top - count.top - count.height / 2) }; };
  const alone = document.getElementById('alone'), state = box(alone.querySelector('.li-badge')), row = box(alone);
  const joined = Array.from(document.querySelectorAll('#chosen .li-sub'), (cell) => { const [first, second] = cell.children;
    return Math.round(box(first).right - box(second).left); });
  return { plain: list('plain'), chosen: list('chosen'), off: Math.abs(state.top + state.height / 2 - row.top - row.height / 2), joined }; }"""


class ListMeasureTests(RoutesHarness):
    async def test_two_lists_line_up_and_a_lone_state_stands_in_the_middle(self) -> None:
        # The body stands in a real page, so the sheets and scripts are the panel's own.
        response = await self.call(OWNER_SESSION, "GET", "/users")
        body = templates.env.from_string(SOURCE).render()
        html = re.sub(r'(<div class="main-body"[^>]*>)', lambda found: found.group(1) + body, response.text, count=1)
        self.assertIn('id="chosen"', html)

        def steps(page: Page) -> dict:
            page.wait_for_selector("#alone .li-go", state="attached")
            return page.evaluate(MEASURE)

        got = await asyncio.to_thread(_drive, html, steps)
        self.assertEqual(got["plain"], got["chosen"])
        self.assertLess(got["off"], 4)
        self.assertEqual(got["joined"][0], got["joined"][1], "a space in the page's text does not widen the dot")


if __name__ == "__main__":
    unittest.main()
