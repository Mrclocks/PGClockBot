"""A figure and the parts it is made of: one card for users, payment methods, clean-up and a limit in use."""

import re
import unittest
from types import SimpleNamespace

from app.services.pg_overview_view import overview_view
from tests.test_overview_redesign import NODE, _render

ROWS = [
    {"icon": "card", "tone": "blue", "label": "<b>کارت</b>", "value": "۳", "weight": 3, "href": "/a"},
    {"icon": "wallet", "tone": "green", "label": "کیف پول", "value": "۱", "weight": 1},
    {"icon": "gift", "tone": "orange", "label": "هدیه", "value": "۰", "weight": 0},
    {"icon": "info", "tone": "gray", "label": "یادداشت", "value": "—"},
]


def _card(**context) -> str:
    from app.api.app import templates

    source = '{% from "_share_card.html" import share_card %}{{ share_card("جمع", "۴", "مورد", rows, meter=meter, pending=pending) }}'
    return templates.env.from_string(source).render({"rows": [], "meter": None, "pending": False, **context})


def _pieces(html: str) -> list[tuple[str, str]]:
    return re.findall(r'<i class="tile--(\w+)" style="--w: ([\d.]+)">', html)


def _pg_body(*, owner: bool = True, stats: dict | None = None, **context) -> str:
    view = overview_view(owner=owner, system_stats=stats if owner else None, user_stats=None if owner else stats,
                         nodes=context.get("nodes_overview", {}).get("nodes"))
    return _render("_pg_dash_body.html", **{"staff": {"pg_is_owner": owner}, "view": view, "host_gauges": None,
                                           "nodes_overview": {"nodes": [], "live": {}}, "reseller_overview": {"ready": True}, **context})


class ShareCardTests(unittest.TestCase):
    def test_a_part_has_the_colour_of_its_row_and_an_empty_part_no_piece(self) -> None:
        html = _card(rows=ROWS)
        self.assertEqual(_pieces(html), [("blue", "3"), ("green", "1")])
        self.assertEqual(html.count('class="hub-row"'), 4, "an empty part keeps its row")
        self.assertIn("کیف پول ۲۵٪", html)
        self.assertNotIn("<b>کارت</b>", html)

    def test_only_a_row_with_a_list_is_a_link(self) -> None:
        self.assertEqual(re.findall(r'<a class="hub-row" href="([^"]*)"', _card(rows=ROWS)), ["/a"])
        self.assertNotIn("<a ", _card(rows=ROWS, pending=True))

    def test_nothing_to_share_draws_an_empty_bar(self) -> None:
        html = _card(rows=[{**ROWS[0], "weight": 0}])
        self.assertEqual(_pieces(html), [])
        self.assertIn('class="share-bar"', html)

    def test_a_limit_in_use_is_one_piece(self) -> None:
        html = _card(meter={"pct": 32, "tone": "blue", "label": "مصرف"})
        self.assertIn("--p: 32", html)
        self.assertEqual(html.count("<i></i>"), 1)
        self.assertIn('aria-valuenow="32"', html)


class PanelUsersCardTests(unittest.TestCase):
    STATS = {"total_user": 6, "online_users": 2, "active_users": 3, "expired_users": 1, "limited_users": 2}

    def test_each_state_opens_the_users_it_counts(self) -> None:
        html = _pg_body(stats=self.STATS, pg_perms=["pg_users"])
        self.assertEqual(re.findall(r'href="/pg/users\?status=(\w+)"', html), ["active", "expired", "limited", "on_hold", "disabled"])
        self.assertEqual(_pieces(html), [("green", "3"), ("red", "1"), ("orange", "2")])
        self.assertIn("۲ نفر آنلاین", html)
        self.assertNotIn("kpi-strip", html, "the total is not broken down twice on one page")

    def test_staff_without_the_users_page_get_figures_but_no_links(self) -> None:
        html = _pg_body(owner=False, stats={"total": 4, "active": 3}, pg_perms=[])
        self.assertIn("کاربران من", html)
        self.assertNotIn("/pg/users", html)

    def test_a_silent_panel_shows_no_zeros(self) -> None:
        html = _pg_body(stats=None)
        card = html.split('class="ds share-card"', 1)[1].split("</section>", 1)[0]
        self.assertIn("پاسارگارد پاسخ نداد", card)
        self.assertNotIn("۰", card)


class PanelNodeRowTests(unittest.TestCase):
    def _row(self, **node) -> str:
        html = _pg_body(stats={"total_user": 1}, nodes_overview={"nodes": [{**NODE, **node}], "live": {}}, pg_perms=["pg_nodes"])
        return re.search(r'<a class="hub-row"[^>]*data-node-id="7".*?</a>', html, re.S).group(0)

    def test_a_connected_node_shows_its_load_and_colours_a_high_one(self) -> None:
        row = self._row(mem_text="91%", mem_tone="err", cpu_tone="ok")
        self.assertRegex(row, r"data-node-load>")
        self.assertRegex(row, r'data-meter="mem" data-tone="err"')

    def test_a_node_that_is_down_or_off_hides_its_load(self) -> None:
        for kind in ("err", "disabled"):
            row = self._row(status_kind=kind, status="خطا")
            self.assertIn(f'data-state="{kind}"', row)
            self.assertIn("data-node-load hidden", row)


class FinanceMethodsCardTests(unittest.TestCase):
    def test_parts_after_the_fourth_are_grey_and_free_sales_take_no_share(self) -> None:
        methods = [{"method": f"m{i}", "label": f"m{i}", "count": 2, "amount": 10, "share_pct": 20} for i in range(5)]
        methods.append({"method": "staff_free", "label": "رایگان مدیر", "count": 1, "amount": 0, "share_pct": 0})
        html = _render("_finance_reports.html", report={"payment_methods": methods}, charts=None, sales_trend=None)
        self.assertEqual([tone for tone, _ in _pieces(html)], ["blue", "green", "orange", "violet", "gray"])
        self.assertIn("<bdi>۱۱</bdi> <i>پرداخت</i>", html)


class AssistantUsageCardTests(unittest.TestCase):
    def _card(self, **usage) -> str:
        page = _render("settings_assistant.html", staff={"permissions": []}, enabled=True, models=[], used_label="۶۴۰ هزار", limit_label="۲ میلیون",
                       limit=2, limit_choices=[(2, "۲ میلیون")], csrf_token="t",
                       usage=SimpleNamespace(**{"percent": 32, "requests": 4, "is_full": False, "is_near_full": False, **usage}))
        return page.split('aria-label="مصرف این ماه"', 1)[1].split("</section>", 1)[0]

    def test_the_bar_turns_orange_near_the_limit_and_red_at_it(self) -> None:
        def bar(html: str) -> list[tuple[str, str]]:
            return re.findall(r'data-tone="(\w*)" style="--p: (\d+)', html)

        self.assertEqual(bar(self._card()), [("", "32")])
        self.assertEqual(bar(self._card(percent=85, is_near_full=True)), [("warn", "85")])
        self.assertEqual(bar(self._card(percent=100, is_near_full=True, is_full=True)), [("err", "100")])


if __name__ == "__main__":
    unittest.main()
