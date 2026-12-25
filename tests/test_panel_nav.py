"""Web panel navigation registry: items per role, active item, real routes, Mini App shortcuts,
and the phone bottom bar."""

from __future__ import annotations

import re
import unittest
from types import SimpleNamespace


from app.api.app import create_api_app, templates
from app.services.guide_catalog import TOPICS
from app.services.marketing_nav import MarketingSection
from app.services.nav_areas import build_areas, panel_nav, section_settings
from app.services.panel_nav import (
    DOCK_SLOTS,
    MINIAPP_OWNER_SHORTCUTS,
    MINIAPP_RESELLER_SHORTCUTS,
    NavViewer,
    build_dock,
    build_sidebar,
    miniapp_shortcuts,
    viewer_from_context,
)

ALL_PG = frozenset({"pg_overview", "pg_users", "pg_admins", "pg_nodes", "pg_groups", "pg_hosts", "pg_templates", "pg_inbounds"})


def viewer(role: str = "admin", *, perms: tuple[str, ...] = (), pg: frozenset[str] = frozenset(), owner: bool = False,
           add_rep: bool = False, manage_rep: bool = False, marketing: tuple[str, ...] = (),
           tools: tuple[tuple[str, str], ...] = ()) -> NavViewer:
    return NavViewer(role=role, perms=frozenset(perms), pg_perms=pg, is_owner=owner, can_add_representative=add_rep,
                     can_manage_representatives=manage_rep, marketing_hrefs=marketing, tool_links=tools)


OWNER = viewer(pg=ALL_PG, owner=True, manage_rep=True, marketing=("/loyalty?tab=overview", "/broadcast"),
               tools=(("پاکسازی سرویس‌ها", "/service-cleanup"), ("بکاپ", "/settings?tab=backup")))
RESELLER = viewer("reseller", perms=("dashboard", "orders", "plans", "tickets", "shop_settings"), add_rep=True,
                  marketing=("/catalog-discounts",))
PG_STAFF = viewer("pg_staff", pg=frozenset({"pg_users", "pg_hosts"}))


def labels(v: NavViewer, path: str = "/home", tab: str = "") -> dict[str, list[str]]:
    return {s.key: [i.label for i in s.items] for s in build_sidebar(v, path=path, tab=tab)}


def active(v: NavViewer, path: str, tab: str = "") -> list[str]:
    return [i.label for s in build_sidebar(v, path=path, tab=tab) for i in s.items if i.active]


class SidebarPerRoleTests(unittest.TestCase):
    def test_owner_sees_system_shop_and_pasarguard_sections_in_order(self) -> None:
        nav = labels(OWNER)
        self.assertEqual(nav["system"], ["امروز", "مرکز اقدام", "ابزار و پاکسازی", "گزارش کارکنان", "تنظیمات سیستم"])
        self.assertEqual(nav["shop"], ["نمای کلی فروشگاه", "کاربران ربات", "نمایندگان", "مالی", "پلن‌ها", "پشتیبانی",
                                       "پیام گروهی", "بازاریابی", "مشتری و سرویس", "تنظیمات ربات"])
        self.assertLessEqual(len(nav["shop"]), 10)
        self.assertEqual(nav["pg"][0], "نمای کلی پاسارگارد")
        self.assertEqual(nav["pg"][-1], "اینباندها")

    def test_reseller_gets_an_account_section_and_only_shop_items(self) -> None:
        sections = build_sidebar(RESELLER, path="/home")
        self.assertEqual([s.label for s in sections], ["حساب", "فروشگاه"])
        nav = labels(RESELLER)
        self.assertEqual(nav["system"], ["امروز", "مرکز اقدام", "حساب و امنیت", "گزارش کارکنان"])
        self.assertEqual(nav["shop"][:4], ["نمای کلی فروشگاه", "اشتراک من", "مشتریان", "نمایندگان من"])
        self.assertEqual(nav["shop"][-1], "تنظیمات فروشگاه")
        for owner_only in ("تنظیمات سیستم", "کاربران ربات", "نمایندگان", "تنظیمات ربات", "تست اتصال سرویس"):
            self.assertNotIn(owner_only, nav["system"] + nav["shop"])

    def test_only_the_platform_account_of_the_pasarguard_owner_sees_the_admin_roles(self) -> None:
        platform = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "pg_permissions": sorted(ALL_PG)}
        shown = {
            "owner": {**platform, "pg_is_owner": True},
            "limited account": {**platform, "pg_is_owner": False},
            "page closed": {**platform, "pg_is_owner": True, "pg_permissions": ["pg_users"]},
            "session without the owner's principal": {"role": "admin", "pg_is_owner": True, "pg_permissions": sorted(ALL_PG)},
            "shop": {**platform, "role": "reseller", "org_depth": 1, "pg_is_owner": True},
            "panel staff": {"role": "pg_staff", "pg_is_owner": True, "pg_permissions": sorted(ALL_PG)},
        }
        for name, staff in shown.items():
            with self.subTest(name):
                pg_items = labels(viewer_from_context(staff, {}, is_owner=True))["pg"]
                self.assertEqual("نقش ادمین‌ها" in pg_items, name == "owner")
        self.assertEqual(active(viewer_from_context(shown["owner"], {}, is_owner=True), "/pg/roles"), ["نقش ادمین‌ها"])

    def test_missing_permission_hides_the_item(self) -> None:
        nav = labels(viewer("reseller", perms=("dashboard",)))
        for hidden in ("مالی", "پلن‌ها", "پشتیبانی", "تنظیمات فروشگاه", "نمایندگان من", "بازاریابی"):
            self.assertNotIn(hidden, nav["shop"])

    def test_pasarguard_staff_sees_only_granted_pages(self) -> None:
        nav = labels(PG_STAFF)
        self.assertNotIn("shop", nav)
        self.assertEqual(nav["system"], ["امروز", "مرکز اقدام", "حساب و امنیت", "پشتیبانی"])
        self.assertEqual(nav["pg"], ["کاربران", "هاست‌ها"])

    def test_no_item_appears_twice_for_any_role(self) -> None:
        for v in (OWNER, RESELLER, PG_STAFF):
            items = [i.label for s in build_sidebar(v, path="/home") for i in s.items]
            self.assertEqual(len(items), len(set(items)), items)

    def test_marketing_entry_opens_the_marketing_list(self) -> None:
        item = next(i for s in build_sidebar(RESELLER, path="/home") for i in s.items if i.key == "marketing")
        self.assertEqual(item.href, "/marketing")


class ActiveItemTests(unittest.TestCase):
    def test_bot_connection_tab_is_part_of_system_settings(self) -> None:
        self.assertEqual(active(OWNER, "/settings", "bot"), ["تنظیمات سیستم"])

    def test_bot_and_system_settings_tabs_light_their_own_entry(self) -> None:
        self.assertEqual(active(OWNER, "/settings", "messages"), ["تنظیمات ربات"])
        self.assertEqual(active(OWNER, "/settings", "backup"), ["تنظیمات سیستم"])
        self.assertEqual(active(OWNER, "/security"), ["تنظیمات سیستم"])
        self.assertEqual(active(OWNER, "/message-variables"), ["تنظیمات ربات"])

    def test_customer_and_service_pages_light_their_own_entry_not_bot_settings(self) -> None:
        for tab in ("customer", "links", "limits", "delivery", "naming", "qr", "guides", "customer_services", "service_cancel"):
            with self.subTest(tab=tab):
                self.assertEqual(active(OWNER, "/settings", tab), ["مشتری و سرویس"])
                self.assertEqual(active(RESELLER, "/shop-settings", tab), ["مشتری و سرویس"])
        self.assertEqual(active(RESELLER, "/shop-settings", "messages"), ["تنظیمات فروشگاه"])
        self.assertEqual(active(RESELLER, "/shop-settings"), ["تنظیمات فروشگاه"])

    def test_the_customer_entry_opens_its_list_for_each_role(self) -> None:
        def entry(v):
            return next(i for s in build_sidebar(v, path="/home") for i in s.items if i.label == "مشتری و سرویس")

        self.assertEqual(entry(OWNER).href, "/settings?tab=customer")
        self.assertEqual(entry(RESELLER).href, "/shop-settings?tab=customer")
        self.assertNotIn("مشتری و سرویس", labels(viewer("reseller", perms=("dashboard",)))["shop"])

    def test_marketing_pages_light_the_marketing_entry(self) -> None:
        self.assertEqual(active(OWNER, "/loyalty"), ["بازاریابی"])

    def test_group_messages_have_their_own_entry_in_the_shop_section(self) -> None:
        self.assertEqual(active(OWNER, "/broadcast"), ["پیام گروهی"])
        shop = viewer("reseller", perms=("broadcast",), marketing=("/shop-broadcast",))
        items = {i.key: i for s in build_sidebar(shop, path="/shop-broadcast") for i in s.items}
        self.assertEqual(items["broadcast"].href, "/shop-broadcast")
        self.assertTrue(items["broadcast"].active)
        # A shop whose only marketing page is group messages gets no empty «بازاریابی» entry.
        self.assertNotIn("marketing", items)

    def test_campaigns_light_marketing_for_staff_without_group_messages(self) -> None:
        campaigns_only = viewer("reseller", perms=("campaigns",), marketing=("/campaigns",))
        self.assertEqual(active(campaigns_only, "/campaigns"), ["بازاریابی"])
        both = viewer("reseller", perms=("campaigns", "broadcast"), marketing=("/campaigns", "/shop-broadcast"))
        self.assertEqual(active(both, "/campaigns"), ["پیام گروهی"])
        self.assertNotIn("بازاریابی", labels(both)["shop"])

    def test_group_messages_entry_follows_the_route_guard(self) -> None:
        self.assertNotIn("پیام گروهی", labels(RESELLER)["shop"])

    def test_finance_subpages_light_finance(self) -> None:
        self.assertEqual(active(OWNER, "/service-cancellations"), ["مالی"])


def _get_routes() -> set[str]:
    app = create_api_app()
    return {r.path for r in app.routes if "GET" in (getattr(r, "methods", None) or set())}


class RealRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.routes = _get_routes()

    def test_every_sidebar_link_has_a_route(self) -> None:
        for v in (OWNER, RESELLER, PG_STAFF):
            for section in build_sidebar(v, path="/home"):
                for item in section.items:
                    self.assertIn(item.href.split("?")[0], self.routes, item.label)

    def test_every_guide_topic_opens_a_real_panel_page(self) -> None:
        for slug, topic in TOPICS.items():
            path = str(topic.get("panel") or "").split("?")[0].rstrip("/") or "/"
            self.assertIn(path, self.routes, slug)


class SectionSettingsTests(unittest.TestCase):
    PAGES = ("users", "resellers", "plans", "inbox", "pg")

    def gears(self, v: NavViewer) -> dict[str, str]:
        sections = build_sidebar(v, path="/home")
        return {page: section_settings(sections, page) for page in self.PAGES}

    def test_the_owner_opens_every_sections_own_settings(self) -> None:
        self.assertEqual(self.gears(OWNER), {
            "users": "/settings?tab=customer", "resellers": "/resellers/settings", "plans": "/settings?tab=delivery",
            "inbox": "/settings?tab=notifications", "pg": "/settings?tab=bot",
        })

    def test_a_shop_gets_its_own_settings_and_never_the_platforms(self) -> None:
        gears = self.gears(viewer("reseller", perms=("users", "shop_settings")))
        self.assertEqual((gears["users"], gears["plans"]), ("/shop-settings?tab=customer", "/shop-settings?tab=delivery"))
        self.assertEqual((gears["resellers"], gears["pg"]), ("", ""))

    def test_staff_without_the_settings_permission_get_no_gear(self) -> None:
        self.assertEqual(set(self.gears(viewer("staff", perms=("users", "plans"))).values()), {""})


class PasarguardColleagueAreaTests(unittest.TestCase):
    def test_a_pasarguard_only_colleague_starts_at_pasarguard_and_keeps_the_action_center(self) -> None:
        areas = build_areas(build_sidebar(PG_STAFF, path="/pg"), path="/pg")
        self.assertEqual([area.label for area in areas], ["پاسارگارد", "پشتیبانی", "تنظیمات"])
        self.assertIn("/inbox", [item.href for item in areas[-1].members])
        self.assertNotIn("/home", [item.href for area in areas for item in area.members])

    def test_a_shop_with_pasarguard_pages_keeps_its_home(self) -> None:
        areas = build_areas(build_sidebar(OWNER, path="/home"), path="/home")
        self.assertEqual((areas[0].href, areas[0].active), ("/home", True))


class MiniAppShortcutTests(unittest.TestCase):
    def test_shortcuts_use_the_sidebar_labels_and_keep_their_ids(self) -> None:
        owner = miniapp_shortcuts(MINIAPP_OWNER_SHORTCUTS)
        self.assertEqual([s["id"] for s in owner], ["resellers", "finance", "users", "tickets", "dashboard"])
        self.assertEqual([s["label"] for s in owner], ["نمایندگان", "مالی", "کاربران ربات", "پشتیبانی", "نمای کلی فروشگاه"])
        shop = miniapp_shortcuts(MINIAPP_RESELLER_SHORTCUTS)
        self.assertEqual([(s["id"], s["path"]) for s in shop],
                         [("home", "/home"), ("finance", "/finance"), ("tickets", "/tickets"), ("shop", "/shop-settings")])


def _nav(staff: dict | None, identity: dict, is_owner: bool, path: str, ctx: dict):
    return panel_nav(staff, identity, is_owner=is_owner, marketing_sections=ctx.get("marketing_sections", ()),
                     tool_sections=ctx.get("tool_sections", ()), path=path) if staff else None


class RenderedSidebarTests(unittest.TestCase):
    def render(self, staff: dict, identity: dict, *, is_owner: bool, path: str = "/home", **ctx) -> str:
        request = SimpleNamespace(query_params={}, url=SimpleNamespace(path=path), state=SimpleNamespace())
        return templates.env.get_template("base.html").render(
            request=request, app_version="t", staff=staff, identity=identity, is_owner=is_owner, path=path,
            nav=_nav(staff, identity, is_owner, path, ctx), **ctx)

    def test_the_sidebar_shows_the_areas_with_the_open_one_and_its_unread_dot(self) -> None:
        html = self.render({"role": "admin", "permissions": []}, {"kind": "owner"}, is_owner=True, path="/inbox",
                           inbox_alert=True, marketing_sections=(MarketingSection("club", "باشگاه", "/loyalty"),))
        nav = html.split("data-side-nav>")[1].split("</nav>")[0]
        self.assertEqual(re.findall(r'<a class="area-item[^"]*" href="([^"]+)"', nav),
                         ["/home", "/users", "/finance", "/store", "/panel-settings"])
        home = re.search(r'<a class="area-item is-active" href="/home" aria-current="page">.*?</a>', nav, re.S).group(0)
        self.assertIn('aria-label="اعلان خوانده‌نشده"', home)
        self.assertEqual(nav.count('aria-current="page"'), 1)
        self.assertEqual(nav.count('class="tile tile--'), 5)

    def test_without_the_areas_the_sidebar_still_lists_every_page(self) -> None:
        # New templates run for a moment with the previous release's Python, which does not send ``nav``.
        request = SimpleNamespace(query_params={}, url=SimpleNamespace(path="/home"), state=SimpleNamespace())
        html = templates.env.get_template("base.html").render(
            request=request, app_version="t", staff={"role": "admin", "permissions": []}, identity={"kind": "owner"},
            is_owner=True, path="/home")
        nav = html.split("data-side-nav>")[1].split("</nav>")[0]
        for href in ("/home", "/users", "/finance", "/plans", "/settings"):
            self.assertIn(f'href="{href}"', nav)
        self.assertNotIn("data-bottom-dock>", html)


def dock_keys(v: NavViewer, path: str = "/home") -> list[str]:
    return [i.key for i in build_dock(build_sidebar(v, path=path)).items]


class BottomBarTests(unittest.TestCase):
    def test_owner_bar_holds_dashboard_plans_finance_and_users(self) -> None:
        dock = build_dock(build_sidebar(OWNER, path="/home"))
        self.assertEqual([i.key for i in dock.items], ["home", "plans", "finance", "users"])
        self.assertEqual([i.short_label for i in dock.items], ["امروز", "پلن‌ها", "مالی", "کاربران"])

    def test_action_center_is_not_in_the_default_bar(self) -> None:
        for v in (OWNER, RESELLER, PG_STAFF, viewer("reseller", perms=("dashboard",)), viewer("staff")):
            self.assertNotIn("inbox", dock_keys(v))

    def test_reseller_bar_uses_customers_and_skips_pages_without_permission(self) -> None:
        self.assertEqual(dock_keys(RESELLER), ["home", "plans", "finance", "customers"])
        self.assertEqual(dock_keys(viewer("reseller", perms=("dashboard", "tickets"))),
                         ["home", "customers", "tickets"])

    def test_pasarguard_staff_bar_has_only_their_pages(self) -> None:
        self.assertEqual(dock_keys(PG_STAFF), ["home", "pg_tickets", "pg_users"])
        with_overview = viewer("pg_staff", perms=("tickets",), pg=frozenset({"pg_users", "pg_overview"}))
        self.assertEqual(dock_keys(with_overview), ["home", "tickets", "pg_users", "pg_overview"])

    def test_a_page_reached_from_two_sidebar_entries_is_in_the_bar_once(self) -> None:
        both_supports = viewer("pg_staff", perms=("tickets",), pg=frozenset({"pg_users"}))
        dock = build_dock(build_sidebar(both_supports, path="/tickets"))
        hrefs = [i.href for i in dock.items]
        self.assertEqual(hrefs.count("/tickets"), 1)
        self.assertEqual(len(hrefs), len(set(hrefs)))
        self.assertEqual(sum(i.active for i in dock.items), 1)

    def test_bar_never_offers_an_item_the_sidebar_hides(self) -> None:
        for v in (OWNER, RESELLER, PG_STAFF, viewer("reseller", perms=("dashboard",)), viewer("staff")):
            sidebar_keys = {i.key for s in build_sidebar(v, path="/home") for i in s.items}
            keys = dock_keys(v)
            self.assertLessEqual(len(keys), DOCK_SLOTS)
            self.assertTrue(set(keys) <= sidebar_keys, keys)

    def test_menu_is_lit_only_when_the_page_is_not_in_the_bar(self) -> None:
        on_finance = build_dock(build_sidebar(OWNER, path="/service-cancellations"))
        self.assertEqual([i.key for i in on_finance.items if i.active], ["finance"])
        self.assertFalse(on_finance.more_active)
        on_cleanup = build_dock(build_sidebar(OWNER, path="/service-cleanup"))
        self.assertFalse(any(i.active for i in on_cleanup.items))
        self.assertTrue(on_cleanup.more_active)

    def test_bar_keeps_the_unread_flag_of_its_items(self) -> None:
        items = {i.key: i for i in build_dock(build_sidebar(OWNER, path="/home")).items}
        self.assertEqual(items["finance"].dot, "cancel_alert")


def _render_page(staff: dict | None, identity: dict, *, is_owner: bool, path: str = "/home", **ctx) -> str:
    request = SimpleNamespace(query_params={}, url=SimpleNamespace(path=path), state=SimpleNamespace())
    return templates.env.get_template("base.html").render(
        request=request, app_version="t", staff=staff, identity=identity, is_owner=is_owner, path=path,
        nav=_nav(staff, identity, is_owner, path, ctx), **ctx)


class RenderedBottomBarTests(unittest.TestCase):
    OWNER_STAFF = {"role": "admin", "permissions": []}

    def bar(self, html: str) -> str:
        return html.split('data-bottom-dock>')[1].split("</nav>")[0]

    def test_bar_renders_the_five_areas_in_order(self) -> None:
        html = _render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True)
        bar = self.bar(html)
        self.assertEqual(re.findall(r'<a href="([^"]+)" class="bottom-dock-item', bar),
                         ["/home", "/users", "/finance", "/store", "/panel-settings"])
        self.assertEqual(re.findall(r'class="bottom-dock-label">([^<]+)<', bar),
                         ["امروز", "مشتری‌ها", "مالی", "فروشگاه", "تنظیمات"])
        self.assertIn('aria-current="page"', bar.split('href="/users"')[0])
        self.assertEqual(bar.count('aria-current="page"'), 1)

    def test_phone_header_has_brand_version_and_search_and_no_hamburger(self) -> None:
        html = _render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True)
        header = html.split('<header class="topbar')[1].split("</header>")[0]
        self.assertRegex(header.split('class="topbar-brand-text"')[1], r'^>\s*<strong dir="auto">[^<]+</strong>')
        self.assertIn('class="topbar-version"', header)
        self.assertIn('id="panel-search-input-top"', header)
        self.assertRegex(header, r'<button type="button" class="topbar-search-close" aria-label="بستن جستجو" data-panel-search-clear>')
        self.assertIn("data-panel-search-input", header)
        self.assertNotIn("menu-toggle", html)

    def test_phone_header_has_the_search_circle_glass_and_the_brand_fold_script(self) -> None:
        html = _render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True)
        header = html.split('<header class="topbar')[1].split("</header>")[0]
        # The closed search circle's glass is a shape of its own, before the field, hidden from screen readers.
        self.assertRegex(header, r'<span class="topbar-search-glass" aria-hidden="true"></span>\s*<div class="side-search topbar-search"')
        self.assertRegex(html, r'<script src="/static/header-motion\.js\?v=[^"]+" defer[^>]*></script>')

    def test_there_is_no_drawer_and_one_search_field_per_screen_size(self) -> None:
        html = _render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True)
        for gone in ("data-drawer-open", "data-drawer-close", "side-backdrop"):
            self.assertNotIn(gone, html)
        self.assertEqual(html.count('id="panel-search-input"'), 1)
        self.assertEqual(html.count("data-panel-search-results"), 2)

    def test_unread_dot_is_shown_on_the_bar_item(self) -> None:
        bar = self.bar(_render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True, cancel_alert=True))
        finance = re.search(r'<a href="/finance".*?</a>', bar, re.S).group(0)
        self.assertIn('aria-label="درخواست لغو در انتظار"', finance)
        quiet = self.bar(_render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True, cancel_alert=False))
        self.assertNotIn("nav-dot", re.search(r'<a href="/finance".*?</a>', quiet, re.S).group(0))

    def test_settings_is_lit_on_a_page_no_other_area_holds(self) -> None:
        bar = self.bar(_render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True, path="/service-cleanup"))
        self.assertIn('<a href="/panel-settings" class="bottom-dock-item is-active" aria-current="page">', bar)
        self.assertEqual(bar.count('aria-current="page"'), 1)

    @staticmethod
    def header_inbox(html: str) -> str:
        header = html.split('<header class="topbar')[1].split("</header>")[0]
        return re.search(r'<a class="topbar-inbox[^"]*" href="/inbox".*?</a>', header, re.S).group(0)

    def test_phone_header_shows_the_action_center_with_its_count(self) -> None:
        html = _render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True, inbox_badge_count=3)
        button = self.header_inbox(html)
        self.assertIn('<span class="topbar-inbox-count" aria-hidden="true">۳</span>', button)
        self.assertIn('aria-label="مرکز اقدام، ۳ اعلان"', button)
        self.assertNotIn("aria-current", button)

    def test_header_action_center_has_no_count_when_nothing_is_waiting(self) -> None:
        button = self.header_inbox(_render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True, inbox_badge_count=0))
        self.assertNotIn("topbar-inbox-count", button)
        self.assertIn('aria-label="مرکز اقدام"', button)

    def test_header_count_is_capped_at_ninety_nine(self) -> None:
        button = self.header_inbox(_render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True, inbox_badge_count=150))
        self.assertIn(">۹۹+</span>", button)

    def test_header_action_center_opens_the_modal(self) -> None:
        html = _render_page(self.OWNER_STAFF, {"kind": "owner"}, is_owner=True)
        button = self.header_inbox(html)
        self.assertIn('data-modal-open="modal-inbox"', button)
        self.assertIn('data-modal-load="/inbox/panel"', button)
        self.assertIn('data-modal-load-target="inbox-modal-body"', button)
        modal = html.split('id="modal-inbox"')[1].split('id="modal-inbox-dismiss"')[0]
        self.assertIn('id="inbox-modal-body" class="edit-modal-body" data-load-fragment', modal)
        self.assertIn('aria-labelledby="modal-inbox-title"', modal)

    def test_header_action_center_is_a_plain_link_on_the_inbox(self) -> None:
        staff = {"role": "reseller", "permissions": ["dashboard"]}
        button = self.header_inbox(_render_page(staff, {"kind": "l1"}, is_owner=False, path="/inbox"))
        self.assertNotIn("data-modal-open", button)

    def test_header_action_center_is_lit_on_the_inbox(self) -> None:
        staff = {"role": "reseller", "permissions": ["dashboard"]}
        button = self.header_inbox(_render_page(staff, {"kind": "l1"}, is_owner=False, path="/inbox"))
        self.assertIn('class="topbar-inbox is-active"', button)
        self.assertIn('aria-current="page"', button)

    def test_signed_out_pages_have_no_bar(self) -> None:
        html = _render_page(None, {}, is_owner=False, path="/login")
        self.assertNotIn("data-bottom-dock", html)


if __name__ == "__main__":
    unittest.main()
