"""page_header(): one header markup for the desktop title row and the phone capsule, with «⋯» only when needed."""

from __future__ import annotations

import re
import unittest


from jinja2 import Environment, FileSystemLoader

ENV = Environment(loader=FileSystemLoader("app/web/templates"), autoescape=True)
ENV.globals["guide_topics"] = {"plans": {"href": "/help/plans/"}}
IMPORT = '{% from "macros.html" import page_header, act_label %}'
SPAN = re.compile(r'<span class="(?P<cls>act-long)"(?P<attrs>[^>]*)>(?P<text>[^<]*)</span>')


def render(body: str) -> str:
    return ENV.from_string(IMPORT + body).render()


class PageHeaderTests(unittest.TestCase):
    def test_primary_more_and_help_render_once_with_the_menu_toggle(self) -> None:
        html = render(
            "{% call(slot) page_header('plans', 'پلن‌ها', help='plans') %}"
            "{% if slot == 'primary' %}<button class=\"btn\" id=\"add\">{{ act_label('افزودن پلن') }}</button>"
            "{% elif slot == 'more' %}<button class=\"btn btn-ghost\" id=\"cat\">برچسب دسته</button>{% endif %}"
            "{% endcall %}"
        )
        self.assertEqual(html.count('id="add"'), 1)
        self.assertEqual(html.count('id="cat"'), 1)
        self.assertIn('data-page-head="capsule"', html)
        self.assertIn('data-modal-open="modal-page-more"', html)
        self.assertEqual(html.count('id="modal-page-more"'), 1)
        # The secondary action sits inside the «⋯» container, the primary one outside it; help sits by the title.
        more = html.split('class="page-more"', 1)[1].split("</div>", 1)[0]
        self.assertIn('id="cat"', more)
        self.assertNotIn('id="add"', more)
        self.assertNotIn("/help/plans/", more)
        self.assertIn('class="page-help-btn" href="/help/plans/"', html.split("</h1>", 1)[1])

    def test_a_page_without_actions_has_only_the_panel_search(self) -> None:
        html = render("{{ page_header('users', 'گزارش کارکنان') }}")
        self.assertNotIn("page-more", html)
        actions = html.split('class="page-head-actions page-head-actions--search"', 1)[1]
        self.assertEqual(actions.count("<button"), 1)
        self.assertIn('aria-label="جستجو در پنل" data-panel-search-open', actions)

    def test_a_page_with_its_own_search_has_the_panel_search_in_its_menu(self) -> None:
        html = render("{{ page_header('trust', 'اعتماد مشتریان', own_search=true) }}")
        self.assertNotIn('class="page-search-btn"', html)
        menu = html.split('class="page-more"', 1)[1].split("</div>", 1)[0]
        self.assertEqual(menu.count("data-panel-search-open"), 1)
        self.assertIn('data-modal-open="modal-page-more"', html)

    def test_the_dashboard_title_leaves_the_search_to_the_dashboard_header(self) -> None:
        self.assertNotIn("data-panel-search-open", render("{{ page_header('home', 'داشبورد', capsule=false) }}"))

    def test_help_alone_is_a_small_question_mark_and_no_menu(self) -> None:
        html = render("{{ page_header('plans', 'پلن‌ها', help='plans') }}")
        self.assertNotIn("modal-page-more", html)
        self.assertIn("page-head-actions--search", html)
        self.assertIn('class="page-help-btn" href="/help/plans/" aria-label="راهنمای پلن‌ها"', html)

    def test_a_primary_action_alone_has_no_menu(self) -> None:
        html = render(
            "{% call(slot) page_header('finance', 'مالی', help='plans') %}"
            "{% if slot == 'primary' %}<button class=\"btn\" id=\"set\">تنظیمات</button>{% endif %}"
            "{% endcall %}"
        )
        self.assertIn('id="set"', html)
        self.assertNotIn("modal-page-more", html)
        self.assertNotIn('id="page-more"', html)

    def test_a_list_search_submits_with_the_round_magnifier(self) -> None:
        html = ENV.from_string('{% from "macros.html" import search_submit %}{{ search_submit() }}').render()
        self.assertIn('class="search-submit" type="submit" aria-label="جستجو"', html)
        self.assertIn("<svg", html)
        self.assertNotIn(">جستجو<", html)

    def test_a_detail_page_has_a_back_button(self) -> None:
        html = render("{{ page_header('bot', 'هویت ربات', back='/settings', back_label='تنظیمات ربات') }}")
        self.assertIn("page-head--detail", html)
        self.assertIn('href="/settings"', html)
        self.assertIn('aria-label="بازگشت به تنظیمات ربات"', html)

    def test_the_dashboard_keeps_its_title_out_of_the_capsule(self) -> None:
        self.assertIn('data-page-head="flow"', render("{{ page_header('home', 'داشبورد', capsule=false) }}"))

    def test_a_header_kept_off_phones_is_a_capsule_everywhere_else(self) -> None:
        html = render("{{ page_header('home', 'امروز', phone=false, note='پنج‌شنبه') }}")
        self.assertIn('data-page-head="capsule" data-phone-brand', html)
        self.assertRegex(html, r'(?s)<div class="page-title">.*<h1>امروز</h1>.*پنج‌شنبه.*</div>')
        self.assertNotIn("data-phone-brand", render("{{ page_header('users', 'کاربران') }}"))

    def test_titles_and_back_labels_are_escaped(self) -> None:
        html = render("{{ page_header('users', '<b>x</b>', back='/s', back_label='<u>z</u>') }}")
        self.assertNotIn("<b>x</b>", html)
        self.assertNotIn("<u>z</u>", html)

    def test_the_words_of_a_round_action_stay_for_screen_readers(self) -> None:
        html = render("{{ act_label('کاربر جدید') }}")
        (words,) = SPAN.finditer(html)
        self.assertEqual(words["text"], "کاربر جدید")
        self.assertNotIn("aria-hidden", words["attrs"])

    def test_a_phone_header_never_holds_more_than_two_circles(self) -> None:
        def header(*slots: str) -> str:
            return render(
                "{% call(slot) page_header('users', 'مشتری‌ها') %}"
                + "".join(f"{{% if slot == '{s}' %}}<button class=\"btn\">{s}</button>{{% endif %}}" for s in slots)
                + "{% endcall %}"
            )

        search = 'class="page-search-btn"'
        self.assertIn(search, header("primary"))
        self.assertIn(search, header("more"))
        full = header("primary", "more")
        self.assertNotIn(search, full)
        menu = full.split('class="page-more"', 1)[1].split("</div>", 1)[0]
        self.assertIn("data-panel-search-open", menu, "the panel search is a row of «⋯» then")

    def test_action_labels_follow_their_own_reading_direction(self) -> None:
        html = render("{{ act_label('New user') }}")
        for match in SPAN.finditer(html):
            self.assertIn('dir="auto"', match["attrs"])


if __name__ == "__main__":
    unittest.main()


class PageMoreMenuIconTests(unittest.TestCase):
    """Every «⋯» row on a phone starts with its own icon (DESIGN_SYSTEM.md §7, «منوی ⋯»)."""

    def test_the_nodes_menu_row_carries_its_icon(self) -> None:
        # The plans page has no «⋯» any more: its categories are a tab.
        from tests.test_marketing_nav import OWNER, _page

        html = _page("pg_nodes.html", "/pg/nodes", OWNER, nodes=[], can_reconnect=True)
        menu = html.split('id="page-more"', 1)[1].split("</div>", 1)[0]
        self.assertIn('class="more-ico"', menu)
        self.assertIn("اتصال مجدد همه", menu)

    def test_the_tag_icon_is_drawn(self) -> None:
        tag = ENV.from_string('{% from "_icons.html" import icon %}{{ icon("tag") }}').render()
        clock = ENV.from_string('{% from "_icons.html" import icon %}{{ icon("no-such-icon") }}').render()
        self.assertNotEqual(tag, clock)
