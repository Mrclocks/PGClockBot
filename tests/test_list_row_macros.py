"""The shared rows, filter menu and link rows every list page draws with: escaping, state words and what is left out."""

from __future__ import annotations

import unittest

from app.api.app import templates

IMPORTS = (
    '{% from "macros.html" import filter_menu, page_links, todo_row, list_find %}'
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
            "{% call todo_row('inbox', name, name) %}{% endcall %}",
            "{{ item_row('m', '۱', name, name) }}",
            "{{ page_links([{'label': name, 'href': '/x', 'icon': 'inbox', 'value': name}]) }}",
        ):
            with self.subTest(source=source):
                html = draw(source, name=name)
                self.assertNotIn(name, html)
                self.assertIn("&lt;b&gt;x&lt;/b&gt;", html)

    def test_a_row_with_a_window_is_a_button_and_one_without_is_not(self) -> None:
        self.assertIn('<button type="button" data-modal-open="m" class="item-open">', draw("{{ item_row('m', '۱', 'الف') }}"))
        self.assertNotIn("<button", draw("{{ item_row('', '۱', 'الف') }}"))

    def test_the_state_is_said_in_words_and_left_out_when_there_is_none(self) -> None:
        on, off, none = (draw("{{ item_row('m', '۱', 'الف', state=state) }}", state=state) for state in (True, False, None))
        self.assertIn(">روشن</span>", on)
        self.assertIn('data-state="off"', off)
        self.assertIn(">خاموش</span>", off)
        self.assertNotIn("badge", none)
        self.assertNotIn("data-state", none)

    def test_a_waiting_row_leaves_out_an_empty_reason_and_value(self) -> None:
        html = draw("{% call todo_row('inbox', 'رسید') %}<button>تأیید</button>{% endcall %}")
        self.assertIn('<div class="todo-acts"><button>تأیید</button></div>', html)
        self.assertNotIn("<small>", html)
        self.assertNotIn("todo-value", html)

    def test_no_neighbour_pages_draw_nothing(self) -> None:
        self.assertEqual(draw("{{ page_links([]) }}").strip(), "")

    def test_the_find_box_stays_hidden_until_its_script_runs(self) -> None:
        self.assertRegex(draw("{{ list_find('rows', 'نام') }}"), r'<div class="search-bar" data-list-find="rows"[^>]* hidden>')


if __name__ == "__main__":
    unittest.main()
