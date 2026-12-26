"""The shared rows, filter menu and link rows every list page draws with: escaping, state words and what is left out."""

from __future__ import annotations

import unittest

from app.api.app import templates

IMPORTS = (
    '{% from "macros.html" import filter_menu, page_act, page_links, row_state, list_find %}'
    '{% from "_ds.html" import item_row %}'
)


def draw(source: str, **ctx) -> str:
    return templates.env.from_string(IMPORTS + source).render(**ctx)


def option(label: str, *, active: bool = False, **extra) -> dict:
    return {"label": label, "href": f"/x?f={label}", "active": active, **extra}


class FilterMenuTests(unittest.TestCase):
    SOURCE = "{{ filter_menu(groups) }}"

    def test_the_button_names_the_chosen_filter_and_marks_it(self) -> None:
        html = draw(self.SOURCE, groups=[{"title": "وضعیت", "options": [option("همه"), option("فعال", active=True, count=1200)]}])
        self.assertIn('class="row-actions filter-menu is-on"', html)
        self.assertIn('aria-label="فیلتر: فعال"', html)
        self.assertEqual(html.count('aria-current="page"'), 1)
        self.assertIn("<small>۱٬۲۰۰</small>", html)
        self.assertNotIn("filter-menu-title", html)

    def test_the_first_choice_is_no_filter(self) -> None:
        html = draw(self.SOURCE, groups=[{"title": "وضعیت", "options": [option("همه", active=True), option("فعال")]}])
        self.assertNotIn("is-on", html)
        self.assertIn('aria-label="فیلتر: همه"', html)

    def test_two_groups_are_titled(self) -> None:
        groups = [{"title": title, "options": [option("همه", active=True)]} for title in ("وضعیت", "نوع")]
        self.assertEqual(draw(self.SOURCE, groups=groups).count('class="filter-menu-title"'), 2)


class RowTests(unittest.TestCase):
    def test_names_from_outside_are_escaped(self) -> None:
        name = "<b>x</b>"
        for source in (
            "{{ row_state([('warn', name), ('active', name)]) }}",
            "{{ item_row('m', name, name) }}",
            "{{ page_links([{'label': name, 'href': '/x', 'icon': 'inbox', 'value': name}]) }}",
            "{{ page_links([{'label': name, 'modal': name, 'icon': 'inbox'}]) }}",
            "{{ page_act('inbox', name, name) }}",
        ):
            with self.subTest(source=source):
                html = draw(source, name=name)
                self.assertNotIn(name, html)
                self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)

    def test_a_row_offers_its_window_and_its_other_actions_only_when_it_has_them(self) -> None:
        self.assertIn('data-modal-open="m"', draw("{{ item_row('m', 'الف') }}"))
        self.assertNotIn("<button", draw("{{ item_row('', 'الف') }}"))
        both = draw("{% call item_row('m', 'الف') %}<form id='other'></form>{% endcall %}")
        self.assertLess(both.index('data-modal-open="m"'), both.index("id='other'"))
        self.assertIn("id='other'", draw("{% call item_row('', 'الف') %}<form id='other'></form>{% endcall %}"))

    def test_the_state_is_said_in_words_and_left_out_when_there_is_none(self) -> None:
        on, off, none = (draw("{{ item_row('m', 'الف', state=state) }}", state=state) for state in (True, False, None))
        self.assertIn(">روشن</span>", on)
        self.assertIn('data-state="off"', off)
        self.assertIn(">خاموش</span>", off)
        self.assertNotIn('class="badge', none)
        self.assertNotIn("data-state", none)

    def test_only_the_word_that_matters_most_is_written_in_the_row(self) -> None:
        html = draw("{{ row_state([('warn', 'منبع ناقص'), ('active', 'روشن')]) }}")
        self.assertIn('<span class="badge warn">منبع ناقص</span>', html)
        self.assertIn('<span class="badge active li-hide">روشن</span>', html)

    def test_no_neighbour_pages_draw_nothing(self) -> None:
        self.assertEqual(draw("{{ page_links([]) }}").strip(), "")

    def test_a_row_above_a_list_leads_to_a_page_or_opens_a_window(self) -> None:
        page = draw("{{ page_links([{'label': 'الف', 'href': '/x', 'icon': 'inbox'}]) }}")
        window = draw("{{ page_links([{'label': 'الف', 'modal': 'm', 'icon': 'inbox'}]) }}")
        self.assertRegex(page, r'<a class="hub-row" href="/x">.*</a>')
        self.assertRegex(window, r'<button class="hub-row" type="button" data-modal-open="m">.*</button>')

    def test_the_find_box_stays_hidden_until_its_script_runs(self) -> None:
        self.assertRegex(draw("{{ list_find('rows', 'نام') }}"), r'<div class="search-bar" data-list-find="rows"[^>]* hidden>')


if __name__ == "__main__":
    unittest.main()
