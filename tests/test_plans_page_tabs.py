"""The plans page shows user plans, reseller plans and packs in tabs under the page header."""
import re
import unittest
from types import SimpleNamespace as NS

from app.api.app import templates
from app.services.plan_category_board import build_plan_board
from app.services.trial_offer import PLACEMENT_LABELS as TRIAL_PLACEMENT_LABELS


def render(*, admin: bool, tab: str | None = None, children: bool = False, plans_: list | None = None, board=None, **params: str) -> str:
    request = NS(url=NS(path="/plans"), query_params=({"tab": tab} if tab else {}) | params, state=NS(), cookies={}, headers={})
    return templates.env.get_template("plans.html").render(
        request=request, staff={"role": "admin"}, is_platform_admin=admin, values={}, plans=[], reseller_plans=plans_ or [],
        reseller_plan_board=board, sells_to_children=children,
        csp_nonce="n", csrf_token="T", pg_limit_cards=[], service_addon_packs=[],
        trial_placement_labels=TRIAL_PLACEMENT_LABELS,
    )


def panel_tag(html: str, name: str) -> str | None:
    match = re.search(rf'<div data-plans-panel="{name}"[^>]*>', html)
    return match.group(0) if match else None


def strip(html: str) -> list[tuple[str, str]]:
    nav = re.search(r'<nav class="section-tabs plans-kinds".*?</nav>', html, re.S).group(0)
    return re.findall(r'<a href="([^"]+)"[^>]*>([^<]+)</a>', nav)


class PlansPageTabsTests(unittest.TestCase):
    def test_owner_sees_the_tabs_right_after_the_header_with_users_first(self):
        html = render(admin=True)
        self.assertEqual(strip(html), [("/plans", "پلن‌ها"), ("/plans?tab=resellers", "پلن نماینده"), ("/plans?tab=packs", "حجم و زمان")])
        self.assertLess(html.index('data-page-head='), html.index("plans-kinds"))
        self.assertLess(html.index("plans-kinds"), html.index('data-plans-panel="users"'))
        self.assertIn("hidden", panel_tag(html, "resellers"))
        self.assertNotIn("hidden", panel_tag(html, "users"))

    def test_the_resellers_tab_is_chosen_by_the_link_without_javascript(self):
        html = render(admin=True, tab="resellers")
        self.assertIn("hidden", panel_tag(html, "users"))
        self.assertNotIn("hidden", panel_tag(html, "resellers"))
        self.assertIn('<a href="/plans?tab=resellers" class="active" aria-current="page">', html)

    def test_each_kind_of_plan_lives_only_in_its_own_panel(self):
        html = render(admin=True)
        resellers_panel = html.index('data-plans-panel="resellers"')
        self.assertLess(html.index("پلن‌های کاربران"), resellers_panel)
        self.assertGreater(html.index('id="reseller-plans"'), resellers_panel)
        self.assertEqual(html.count("<div"), html.count("</div>"))

    def test_a_shop_gets_no_reseller_tab_and_no_reseller_panel(self):
        for tab in (None, "resellers"):
            html = render(admin=False, tab=tab)
            self.assertEqual([href for href, _label in strip(html)], ["/plans", "/plans?tab=packs"])
            self.assertIsNone(panel_tag(html, "resellers"))
            self.assertNotIn("hidden", panel_tag(html, "users"))
            self.assertNotIn('id="reseller-plans"', html)

    def test_a_representative_with_the_right_gets_the_tab_of_its_sub_representatives(self):
        self.assertEqual(strip(render(admin=False, children=True)), [
            ("/plans", "پلن‌ها"), ("/resellers/child-plans", "زیرمجموعه"), ("/plans?tab=packs", "حجم و زمان"),
        ])

    def test_packs_are_a_tab_of_their_own(self):
        for admin in (True, False):
            html = render(admin=admin, tab="packs")
            self.assertNotIn("hidden", panel_tag(html, "packs"))
            self.assertIn("hidden", panel_tag(html, "users"))

    def test_categories_have_no_tab_and_the_old_address_opens_the_user_plans(self):
        html = render(admin=True, tab="categories")
        self.assertIsNone(panel_tag(html, "categories"))
        self.assertNotIn("hidden", panel_tag(html, "users"))

    def test_each_list_adds_categories_of_its_own_kind(self):
        openers = re.findall(r'data-category-new data-category-for="(\w+)"', render(admin=True))
        self.assertEqual(openers, ["users", "resellers"])
        self.assertEqual(re.findall(r'data-category-new data-category-for="(\w+)"', render(admin=False)), ["users"])

    def test_packages_stand_under_their_category(self):
        plan = NS(id=3, name="<b>x</b>", category_id=5, price=0, plan_kind="subscription", billing_mode="payg", is_system=False,
                  is_active=True, price_per_gb=1500, included_gb=0, duration_days=0)
        category = NS(id=5, name="طلایی", audience="resellers", is_active=True, sort_order=0, button_style=None, description=None)
        html = render(admin=True, tab="resellers", plans_=[plan], board=build_plan_board([plan], [category], audience="resellers"))
        board = html[html.index('id="reseller-category-board"'):]
        self.assertLess(board.index('id="plan-cat-5"'), board.index("&lt;b&gt;x"))
        self.assertIn('data-plan-audience="resellers" data-plan-kind="fixed" data-plan-category="5"', board)
        self.assertIn("مصرفی", board)
        self.assertNotIn("پلن دلخواه در این دسته", board[:board.index("</tbody>")])

    def test_the_tab_script_is_loaded_with_the_csp_nonce(self):
        self.assertIn('plans-tabs.js?v=', render(admin=True))
        self.assertRegex(render(admin=True), r'<script src="/static/plans-tabs\.js[^"]*" nonce="n" defer></script>')


if __name__ == "__main__":
    unittest.main()
