"""page_header(): one header markup for the desktop title row and the phone capsule, with «⋯» only when needed."""

from __future__ import annotations

import re
import unittest


from jinja2 import Environment, FileSystemLoader

from app.services.numbers import to_fa_digits

ENV = Environment(loader=FileSystemLoader("app/web/templates"), autoescape=True)
ENV.filters["fa"] = to_fa_digits
IMPORT = '{% from "macros.html" import page_header, act_label %}'
SPAN = re.compile(r'<span class="(?P<cls>act-long)"(?P<attrs>[^>]*)>(?P<text>[^<]*)</span>')


def render(body: str) -> str:
    return ENV.from_string(IMPORT + body).render()


class PageHeaderTests(unittest.TestCase):
    def test_primary_and_more_render_once_with_the_menu_toggle(self) -> None:
        html = render(
            "{% call(slot) page_header('plans', 'پلن‌ها') %}"
            "{% if slot == 'primary' %}<button class=\"btn\" id=\"add\">{{ act_label('افزودن پلن') }}</button>"
            "{% elif slot == 'more' %}<button class=\"btn btn-ghost\" id=\"cat\">دسته‌ها</button>{% endif %}"
            "{% endcall %}"
        )
        self.assertEqual(html.count('id="add"'), 1)
        self.assertEqual(html.count('id="cat"'), 1)
        self.assertIn('data-page-head="capsule"', html)
        self.assertIn('data-modal-open="modal-page-more"', html)
        self.assertEqual(html.count('id="modal-page-more"'), 1)
        # The secondary action sits inside the «⋯» container, the primary one outside it.
        more = html.split('class="page-more"', 1)[1].split("</div>", 1)[0]
        self.assertIn('id="cat"', more)
        self.assertNotIn('id="add"', more)

    def test_a_page_without_actions_has_no_actions_box(self) -> None:
        html = render("{{ page_header('users', 'گزارش کارکنان') }}")
        self.assertNotIn("page-more", html)
        self.assertNotIn("page-head-actions", html)

    def test_the_panel_search_is_the_header_circle_of_every_page_never_a_part_of_one_page(self) -> None:
        for slots in ("", "{% if slot == 'more' %}<button class=\"btn\">x</button>{% endif %}"):
            with self.subTest(slots=slots):
                html = render("{% call(slot) page_header('trust', 'اعتماد مشتریان') %}" + slots + "{% endcall %}")
                self.assertNotIn("data-panel-search-open", html)

    def test_a_primary_action_alone_has_no_menu(self) -> None:
        html = render(
            "{% call(slot) page_header('finance', 'مالی') %}"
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
        capsule = html.split('class="page-head-main"', 1)[1]
        self.assertLess(capsule.index("page-back"), capsule.index("page-title"), "the arrow starts the title's own capsule")

    def test_the_dashboard_keeps_its_title_out_of_the_capsule(self) -> None:
        self.assertIn('data-page-head="flow"', render("{{ page_header('home', 'داشبورد', capsule=false) }}"))

    def test_a_header_kept_off_phones_is_a_capsule_everywhere_else(self) -> None:
        html = render("{{ page_header('home', 'خانه', phone=false, note='پنج‌شنبه') }}")
        self.assertIn('data-page-head="capsule" data-phone-brand', html)
        self.assertRegex(html, r'(?s)<div class="page-title">.*<h1>خانه</h1>.*پنج‌شنبه.*</div>')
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

    def test_action_labels_follow_their_own_reading_direction(self) -> None:
        html = render("{{ act_label('New user') }}")
        for match in SPAN.finditer(html):
            self.assertIn('dir="auto"', match["attrs"])

    def test_the_gear_is_also_a_row_of_the_menu_only_beside_a_primary_action(self) -> None:
        # The narrowest phones have no room for a third circle; with two circles the gear keeps its place.
        body = (
            "{%% call(slot) page_header('plans', 'پلن‌ها', settings='/s') %%}"
            "{%% if slot == 'more' %%}<a class=\"btn\">x</a>{%% endif %%}%s{%% endcall %%}"
        )
        alone = render(body % "")
        beside = render(body % "{% if slot == 'primary' %}<button class=\"btn\">+</button>{% endif %}")
        self.assertEqual((alone.count('href="/s"'), alone.count("page-settings-row")), (1, 0))
        self.assertEqual((beside.count('href="/s"'), beside.count("page-settings-row")), (2, 1))

    def test_a_copied_value_of_a_card_ends_with_the_copy_capsule(self) -> None:
        html = ENV.from_string('{% from "_card_rows.html" import card_copy %}{{ card_copy("آیدی", "<7>") }}').render()
        self.assertIn('<button type="button" class="magic-link-copy" data-copy="&lt;7&gt;"', html)
        self.assertNotIn('<button type="button" class="card-row"', html)

if __name__ == "__main__":
    unittest.main()


class SingleOptionTests(unittest.TestCase):
    """A lone option stands on the page itself, and only when there is something to do (DESIGN_SYSTEM.md §7)."""

    def test_the_job_of_a_whole_list_is_a_row_under_it(self) -> None:
        from tests.test_marketing_nav import OWNER, _page

        nodes = [{"id": 1, "name": "de1", "status": "connected"}]
        for page, path, action, some, none in (
            ("pg_nodes.html", "/pg/nodes", "/pg/nodes/reconnect-all", {"nodes": nodes, "can_reconnect": True}, {"nodes": [], "can_reconnect": True}),
            ("pg_nodes.html", "/pg/nodes", "/pg/nodes/reconnect-all", {"nodes": nodes, "can_reconnect": True}, {"nodes": nodes, "can_reconnect": False}),
            ("inbox.html", "/inbox", "/inbox/dismiss/reset", {"entries": [], "inbox_hidden_by_dismiss": 2}, {"entries": [], "inbox_hidden_by_dismiss": 0}),
        ):
            with self.subTest(page=page, none=none):
                shown, hidden = _page(page, path, OWNER, **some), _page(page, path, OWNER, **none)
                self.assertRegex(shown, rf'<form method="post" action="{action}"[^>]*class="ds page-act')
                self.assertNotIn(f'action="{action}"', hidden)
                self.assertNotIn('id="page-more"', shown)

    def test_a_menu_is_left_out_when_the_viewer_or_the_page_leaves_it_one_option(self) -> None:
        from tests.test_marketing_nav import OWNER, _page

        for page, path, few, many in (
            ("channels.html", "/channels", {"channels": [], "active_channels": []}, {"channels": [], "active_channels": [{"id": 1, "title": "کانال"}]}),
        ):
            with self.subTest(page=page):
                alone, menu = _page(page, path, OWNER, **few), _page(page, path, OWNER, **many)
                self.assertNotIn('id="page-more"', alone)
                self.assertIn('class="ds page-links"', alone)
                self.assertIn('id="page-more"', menu)
                self.assertNotIn('class="ds page-links"', menu)

    def test_the_templates_of_a_group_message_open_from_its_header_even_when_they_stand_alone(self) -> None:
        from tests.test_marketing_nav import OWNER, _page

        page = _page("broadcast.html", "/shop-broadcast", OWNER, page_path="/shop-broadcast", is_platform=False)
        menu = page.split('id="page-more"', 1)[1].split('class="page-more-btn"', 1)[0]
        self.assertEqual(menu.count('data-modal-open="modal-msg-presets"'), 1)
        self.assertEqual(len(re.findall(r'class="btn\b', menu)), 1)
        self.assertNotIn('class="ds page-links"', page)

    def test_a_single_way_on_from_a_list_is_a_row_above_it(self) -> None:
        from tests.test_marketing_nav import OWNER, _page

        ctx = {"rows": [], "counts": {"blocked": 12}, "filter": "blocked",
               "filter_href": lambda filter_key="all", q="", color=None: "/users"}
        shown = _page("users.html", "/users", OWNER, **ctx, held_services=3)
        self.assertRegex(shown, r'<a class="hub-row" href="/services/held">.*<span class="hub-value">۳</span>')
        self.assertRegex(shown, r'<button class="hub-row" type="button" data-modal-open="modal-users-bulk">.*۱۲ کاربر')
        self.assertNotIn('id="page-more"', shown)
        self.assertNotIn('class="ds page-links"', _page("users.html", "/users", OWNER, **{**ctx, "filter": "all"}, held_services=0))


class PageMoreMenuIconTests(unittest.TestCase):
    """Every «⋯» row on a phone starts with its own icon (DESIGN_SYSTEM.md §7, «منوی ⋯»)."""

    def test_every_menu_row_carries_its_icon(self) -> None:
        from tests.test_marketing_nav import OWNER, _page

        menu = _page("broadcast.html", "/broadcast", OWNER, campaigns_page="/campaigns", channels_page="/channels").split('id="page-more"', 1)[1].split('class="page-more-btn"', 1)[0]
        rows = len(re.findall(r'class="btn\b', menu))
        self.assertGreaterEqual(rows, 2)
        self.assertEqual(menu.count("more-ico"), rows)

    def test_the_tag_icon_is_drawn(self) -> None:
        tag = ENV.from_string('{% from "_icons.html" import icon %}{{ icon("tag") }}').render()
        clock = ENV.from_string('{% from "_icons.html" import icon %}{{ icon("no-such-icon") }}').render()
        self.assertNotEqual(tag, clock)
