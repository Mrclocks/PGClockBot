"""Marketing & loyalty navigation exposes exactly the sections a role may open."""

from __future__ import annotations

import unittest
from pathlib import Path


from fastapi import HTTPException
from jinja2 import Environment, FileSystemLoader, select_autoescape

from app.api.catalog_discounts import authorized_scope
from app.services.campaign_optout_button import LABEL_LIMIT, optout_button
from app.api.customer_features import feature_scope
from app.api.loyalty_pages import _shop_scope
from app.services.funnel_access import funnel_shop_scope
from app.services.gift_codes import gift_code_scope
from app.services.authz import authz_from_staff, can_shop
from app.api.shop_broadcast_pages import shop_broadcast_scope
from app.services.marketing_nav import (
    BROADCAST,
    CHANNELS,
    group_message_page,
    CAMPAIGNS,
    CASHBACK,
    CLUB,
    CLUB_REFERRAL,
    CLUB_REWARDS,
    CLUB_RULES,
    CLUB_SETTINGS,
    CLUB_TIERS,
    CLUB_TRANSACTIONS,
    CLUB_WHEEL,
    DISCOUNT_RULES,
    DISCOUNTS,
    FUNNEL,
    GIFT_CODES,
    RANDOM_DISCOUNTS,
    REFERRAL_GIFTS,
    SHOP_BROADCAST,
    TRIAL_USERS,
    MarketingSection,
    marketing_groups,
    marketing_area_nav,
    marketing_hub_sections,
    marketing_tabs,
    marketing_sections,
)

# Every club page a role with the loyalty permission opens; the referral texts need shop settings too.
CLUB_PAGES = [CLUB, CLUB_SETTINGS, CLUB_RULES, CLUB_REWARDS, CLUB_WHEEL, CLUB_TIERS, CLUB_TRANSACTIONS]

TEMPLATES = Path(__file__).resolve().parents[1] / "app/web/templates"

OWNER = {
    "role": "admin",
    "permissions": [],
    "org_principal_id": 1,
    "org_depth": 0,
    "org_parent_id": None,
    "org_status": "active",
}
LEGACY_ADMIN = {"role": "admin", "permissions": []}


def _reseller(permissions: list[str], shop_id: int | None = 5) -> dict:
    return {"role": "reseller", "permissions": permissions, "bot_user_id": shop_id}


PROFILES = [
    OWNER,
    LEGACY_ADMIN,
    _reseller(["campaigns"]),
    _reseller(["loyalty"]),
    _reseller(["loyalty", "campaigns"]),
    _reseller(["catalog_discounts"]),
    _reseller(["catalog_discounts"], shop_id=None),
    _reseller(["plans"]),
    _reseller(["payments"]),
    _reseller(["orders"], shop_id=None),
    _reseller(["campaigns"], shop_id=None),
    _reseller([]),
    {"role": "pg_staff", "permissions": ["loyalty", "campaigns"]},
]


def _campaigns_route_allows(staff: dict) -> bool:
    try:
        feature_scope(staff, "campaigns")
    except HTTPException:
        return False
    return True


def _gift_codes_route_allows(staff: dict) -> bool:
    try:
        gift_code_scope(staff)
    except PermissionError:
        return False
    return True


def _funnel_route_allows(staff: dict) -> bool:
    try:
        funnel_shop_scope(staff)
    except PermissionError:
        return False
    return True


def _discounts_route_allows(staff: dict) -> bool:
    try:
        authorized_scope(staff)
    except HTTPException:
        return False
    return True


def _loyalty_route_allows(staff: dict) -> bool:
    """``GET /loyalty``: ``require_perm("loyalty")`` then a resolvable shop scope."""
    if not can_shop(authz_from_staff(staff), "loyalty"):
        return False
    try:
        _shop_scope(staff)
    except ValueError:
        return False
    return True


def _keys(staff: dict | None) -> list[str]:
    return [section.key for section in marketing_sections(staff)]


class MarketingSectionVisibilityTests(unittest.TestCase):
    def test_unauthenticated_sees_nothing(self):
        self.assertEqual(marketing_sections(None), ())
        self.assertEqual(marketing_sections({}), ())

    def test_owner_sees_every_section_in_order(self):
        self.assertEqual(
            _keys(OWNER),
            [*CLUB_PAGES, CLUB_REFERRAL, REFERRAL_GIFTS, CASHBACK, DISCOUNTS, DISCOUNT_RULES, GIFT_CODES, RANDOM_DISCOUNTS,
             CAMPAIGNS, TRIAL_USERS, FUNNEL, BROADCAST, CHANNELS],
        )

    def test_topics_list_rewards_by_priority(self):
        groups = {g.key: [s.key for s in g.sections] for g in marketing_groups(marketing_sections(OWNER))}
        self.assertEqual(
            groups["club"],
            [CLUB, CLUB_SETTINGS, CLUB_RULES, CLUB_REWARDS, CLUB_WHEEL, CLUB_TIERS, CLUB_REFERRAL, REFERRAL_GIFTS,
             CASHBACK, CLUB_TRANSACTIONS],
        )
        self.assertEqual(groups["offers"], [DISCOUNTS, DISCOUNT_RULES, GIFT_CODES, RANDOM_DISCOUNTS])

    def test_legacy_admin_without_owner_principal_gets_no_tenant_sections(self):
        self.assertEqual(marketing_sections(LEGACY_ADMIN), ())

    def test_reseller_sees_only_the_features_granted_to_them(self):
        self.assertEqual(
            _keys(_reseller(["loyalty", "campaigns"])),
            [*CLUB_PAGES, CAMPAIGNS],
        )
        # Group messages need their own permission; campaigns alone do not open them.
        self.assertEqual(_keys(_reseller(["campaigns"])), [CAMPAIGNS])
        self.assertEqual(_keys(_reseller(["loyalty"])), CLUB_PAGES)

    def test_discounts_follow_their_own_permission(self):
        self.assertEqual(_keys(_reseller(["catalog_discounts"])), [DISCOUNTS])
        self.assertNotIn(DISCOUNTS, _keys(_reseller(["loyalty", "campaigns"])))
        self.assertEqual(_keys(_reseller(["catalog_discounts"], shop_id=None)), [])

    def test_funnel_follows_the_orders_or_payments_permission(self):
        self.assertEqual(_keys(_reseller(["payments"])), [FUNNEL])
        self.assertEqual(_keys(_reseller(["orders"])), [FUNNEL])
        self.assertEqual(_keys(_reseller(["orders", "gift_codes"])), [GIFT_CODES, FUNNEL])
        self.assertEqual(_keys(_reseller(["orders"], shop_id=None)), [])
        self.assertNotIn(FUNNEL, _keys(_reseller(["plans", "loyalty"])))

    def test_gift_codes_follow_the_gift_codes_permission(self):
        self.assertEqual(_keys(_reseller(["gift_codes"])), [GIFT_CODES])
        self.assertNotIn(GIFT_CODES, _keys(_reseller(["plans"])))
        self.assertNotIn(GIFT_CODES, _keys(_reseller(["orders"])))
        self.assertEqual(_keys(_reseller(["gift_codes"], shop_id=None)), [])
        self.assertNotIn(GIFT_CODES, _keys(_reseller(["loyalty", "campaigns"])))

    def test_reseller_never_sees_owner_broadcast(self):
        every_perm = ["loyalty", "campaigns", "broadcast", "shop_settings", "dashboard"]
        self.assertNotIn(BROADCAST, _keys(_reseller(every_perm)))

    def test_reseller_sees_shop_broadcast_only_with_broadcast_permission(self):
        self.assertEqual(_keys(_reseller(["broadcast"])), [SHOP_BROADCAST])
        self.assertNotIn(SHOP_BROADCAST, _keys(_reseller(["campaigns"])))
        self.assertNotIn(SHOP_BROADCAST, _keys(_reseller(["shop_settings"])))
        self.assertEqual(_keys(_reseller(["broadcast"], shop_id=None)), [])

    def test_owner_does_not_see_shop_broadcast_tab(self):
        self.assertNotIn(SHOP_BROADCAST, _keys(OWNER))

    def test_reseller_without_feature_permission_sees_nothing(self):
        self.assertEqual(_keys(_reseller(["dashboard", "tickets"])), [])

    def test_campaigns_hidden_when_reseller_has_no_shop(self):
        self.assertEqual(_keys(_reseller(["campaigns"], shop_id=None)), [])
        self.assertEqual(_keys(_reseller(["campaigns"], shop_id=0)), [])

    def test_pg_staff_sees_nothing(self):
        staff = {"role": "pg_staff", "permissions": ["loyalty", "campaigns"]}
        self.assertEqual(marketing_sections(staff), ())

    def test_forged_owner_flag_on_a_reseller_grants_nothing(self):
        staff = _reseller([])
        staff["web_owner"] = True
        staff["is_owner"] = True
        self.assertEqual(marketing_sections(staff), ())

    def test_visibility_matches_the_route_guards(self):
        for staff in PROFILES + [_reseller(["broadcast"]), _reseller(["broadcast"], shop_id=None)]:
            with self.subTest(staff=staff):
                self.assertEqual(CAMPAIGNS in _keys(staff), _campaigns_route_allows(staff))
                self.assertEqual(DISCOUNTS in _keys(staff), _discounts_route_allows(staff))
                self.assertEqual(GIFT_CODES in _keys(staff), _gift_codes_route_allows(staff))
                self.assertEqual(FUNNEL in _keys(staff), _funnel_route_allows(staff))
                self.assertEqual(CLUB in _keys(staff), _loyalty_route_allows(staff))
                self.assertEqual(CLUB_TRANSACTIONS in _keys(staff), _loyalty_route_allows(staff))
                self.assertEqual(SHOP_BROADCAST in _keys(staff), _shop_broadcast_route_allows(staff))


def _shop_broadcast_route_allows(staff: dict) -> bool:
    try:
        shop_broadcast_scope(staff)
    except HTTPException:
        return False
    return True


def _render_list(sections) -> str:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.from_string('{% from "_settings_hub.html" import settings_hub %}{{ settings_hub(rows) }}')
    return template.render(rows=marketing_hub_sections(sections))


class MarketingGroupsTests(unittest.TestCase):
    def test_eight_pages_become_five_topics(self):
        groups = marketing_groups(marketing_sections(OWNER))
        self.assertEqual([g.label for g in groups],
                         ["باشگاه مشتریان", "تخفیف و کد هدیه", "کاربران تست", "رفتار کاربر", "کانال‌ها"])
        keys = [s.key for g in groups for s in g.sections]
        # Group messages (and the campaigns merged into them) have their own sidebar entry, not a list row.
        expected = [s.key for s in marketing_sections(OWNER) if s.key not in (BROADCAST, SHOP_BROADCAST, CAMPAIGNS)]
        self.assertEqual(sorted(keys), sorted(expected))

    def test_campaigns_are_listed_only_for_staff_without_group_messages(self):
        alone = marketing_groups(marketing_sections(_reseller(["campaigns"])))
        self.assertEqual([s.key for g in alone for s in g.sections], [CAMPAIGNS])
        with_group_messages = marketing_groups(marketing_sections(_reseller(["campaigns", "broadcast"])))
        self.assertNotIn(CAMPAIGNS, [s.key for g in with_group_messages for s in g.sections])

    def test_a_topic_without_allowed_pages_is_left_out(self):
        groups = marketing_groups(marketing_sections(_reseller(["campaigns", "loyalty"])))
        self.assertNotIn("تخفیف و کد هدیه", [g.label for g in groups])

    def test_pages_of_one_subject_share_a_row_and_a_tab_strip(self):
        sections = marketing_sections(OWNER)
        rows = {row.label: row.href for hub in marketing_hub_sections(sections) for row in hub.rows}
        self.assertEqual(rows["تخفیف‌ها"], "/catalog-discounts")
        self.assertEqual(rows["دعوت دوستان"], "/loyalty?tab=referral")
        self.assertFalse({"تخفیف خودکار", "تخفیف تصادفی", "کد هدیه", "هدیهٔ دعوت"} & rows.keys())
        tabs = marketing_tabs(sections, "/random-discounts")
        self.assertEqual([tab.href for tab in tabs],
                         ["/catalog-discounts", "/discount-rules", "/random-discounts", "/gift-codes"])
        self.assertEqual([tab.href for tab in tabs if tab.is_active], ["/random-discounts"])
        self.assertEqual(marketing_area_nav(sections, "/random-discounts").active_href, "/catalog-discounts")

    def test_a_lone_page_of_a_shared_row_keeps_its_own_name_and_no_strip(self):
        sections = marketing_sections(_reseller(["random_discounts"]))
        rows = [(row.label, row.href) for hub in marketing_hub_sections(sections) for row in hub.rows]
        self.assertEqual(rows, [("تخفیف تصادفی", "/random-discounts")])
        self.assertEqual(marketing_tabs(sections, "/random-discounts"), ())

    def test_the_strip_offers_only_pages_the_viewer_may_open(self):
        sections = marketing_sections(_reseller(["random_discounts", "catalog_discounts"]))
        allowed = {section.href for section in sections}
        strip = {tab.href for tab in marketing_tabs(sections, "/catalog-discounts")}
        self.assertTrue({"/catalog-discounts", "/random-discounts"} <= strip <= allowed)

    def test_missing_sections_render_an_empty_list(self):
        self.assertNotIn("hub-row", _render_list(()))

    def test_list_labels_are_escaped(self):
        hostile = (
            MarketingSection(CLUB, "<script>alert(1)</script>", "/loyalty"),
            MarketingSection(CLUB_TRANSACTIONS, "<script>alert(2)</script>", "/loyalty?tab=transactions"),
        )
        html = _render_list(hostile)
        self.assertNotIn("<script>", html)
        self.assertIn("&lt;script&gt;", html)


if __name__ == "__main__":
    unittest.main()


def _request(path: str):
    from starlette.requests import Request

    return Request(
        {
            "type": "http",
            "asgi": {"version": "3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": [(b"host", b"example.test")],
            "client": ("127.0.0.1", 123),
            "server": ("example.test", 443),
            "state": {},
        }
    )


def _page(name: str, path: str, staff: dict, **extra) -> str:
    from app.api.app import render

    ctx = {"staff": staff, "history": [], "audience_labels": {}, **extra}
    return render(_request(path), name, ctx).body.decode("utf-8")


class MarketingNavRenderedPageTests(unittest.TestCase):
    """The real ``render()`` path: the sidebar entry and the way back to the list follow the role."""

    def test_owner_gets_both_sidebar_entries_and_broadcast_is_a_top_level_page(self):
        html = _page("broadcast.html", "/broadcast", OWNER)
        self.assertIn('<a href="/marketing" class="nav-item', html)
        self.assertIn('<a href="/broadcast" class="nav-item', html)
        self.assertNotIn('aria-label="بازگشت به بازاریابی"', html)

    def test_reseller_with_campaigns_only_returns_to_the_marketing_list(self):
        staff = _reseller(["campaigns"])
        html = _page(
            "customer_features.html",
            "/campaigns",
            staff,
            audiences={},
            audience="trial",
            days=7,
            count=0,
            limit=10,
            campaigns=[],
            mode="campaigns",
            optout=optout_button({}),
            optout_label_limit=LABEL_LIMIT,
            group_page=group_message_page(staff),
        )
        self.assertIn('href="/marketing" aria-label="بازگشت به بازاریابی"', html)
        self.assertNotIn('href="/shop-broadcast"', html)
        self.assertNotIn('href="/broadcast"', html)

    def test_reseller_with_group_messages_returns_there_from_campaigns(self):
        staff = _reseller(["campaigns", "broadcast"])
        self.assertEqual(group_message_page(staff), "/shop-broadcast")
        self.assertEqual(group_message_page(OWNER), "/broadcast")
        html = _page(
            "customer_features.html",
            "/campaigns",
            staff,
            audiences={},
            audience="trial",
            days=7,
            count=0,
            limit=10,
            campaigns=[],
            mode="campaigns",
            optout=optout_button({}),
            optout_label_limit=LABEL_LIMIT,
            group_page="/shop-broadcast",
        )
        self.assertIn('href="/shop-broadcast" aria-label="بازگشت به پیام گروهی"', html)
        self.assertNotIn('href="/broadcast"', html)
        self.assertNotIn('href="/loyalty', html)

    def test_reseller_without_marketing_permissions_gets_no_entry(self):
        html = _page("broadcast.html", "/broadcast", _reseller(["dashboard"]))
        self.assertNotIn('<a href="/marketing" class="nav-item', html)
        self.assertNotIn('href="/broadcast"', html)
        self.assertNotIn('href="/campaigns"', html)


class MarketingNavDiscountsPageTests(unittest.TestCase):
    def test_discounts_page_keeps_its_sidebar_entry_and_way_back(self):
        staff = _reseller(["catalog_discounts", "loyalty"])
        html = _page(
            "catalog_discounts.html",
            "/catalog-discounts",
            staff,
            discounts=[],
            plans=[],
            categories=[],
            announcement_status=None,
            deadlines={},
            next_before=None,
            scopes={},
            modes={},
            request_key="k",
        )
        self.assertIn('<a href="/marketing" class="nav-item', html)
        self.assertIn('href="/marketing" aria-label="بازگشت به بازاریابی"', html)
        self.assertNotIn('href="/broadcast"', html)
