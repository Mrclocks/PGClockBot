"""«گزارش قطعی» tab of «پشتیبانی»: access, shop scope, the tab strip, settings form, resolving and escaping."""

from __future__ import annotations

import httpx
from fastapi import FastAPI, HTTPException
from sqlalchemy import select

from app.api.outage_pages import outage_scope, register_outage_pages
from app.db.models import BotUser, OutageIncident, ResellerSetting
from app.services import outage_reports
from app.services.authz import authz_from_staff, can_shop
from app.services.outage_reports import ReportDraft
from app.services.outage_settings import ENABLED_KEY, THRESHOLD_KEY, WINDOW_KEY
from app.services.panel_nav import build_sidebar, viewer_from_context
from app.services.resellers import RESELLER_SETTINGS_TABS
from app.services.settings_tab_groups import group_settings_tabs, tabs_with_page_tabs
from app.services.support_nav import OUTAGE_PAGE, support_tabs
from app.services.users import SETTINGS_TABS, clear_settings_cache, set_settings_bulk
from tests.postgres_support import PostgresTestCase, add_shop_users

SHOP = 41
OTHER = 42
OWNER = {"role": "admin", "permissions": [], "org_principal_id": 1, "org_depth": 0, "org_parent_id": None, "org_status": "active"}
SHOP_STAFF = {"role": "reseller", "permissions": ["outage_reports", "shop_settings", "tickets"], "bot_user_id": SHOP}
VIEW_ONLY = {"role": "reseller", "permissions": ["outage_reports"], "bot_user_id": SHOP}
NO_PERMISSION = {"role": "reseller", "permissions": ["shop_settings"], "bot_user_id": SHOP}
OTHER_STAFF = {"role": "reseller", "permissions": ["outage_reports", "shop_settings"], "bot_user_id": OTHER}
SETTINGS = {
    ENABLED_KEY: "1", "outage_notify_reporters": "1", WINDOW_KEY: "90", THRESHOLD_KEY: "5",
    "operators": ["irancell", "mci"], "provinces_mode": "some", "provinces": ["thr", "esf"],
}


def _render(request, name, ctx, status_code=200):
    from app.api.app import render

    return render(request, name, ctx, status_code=status_code)


class OutagePageCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER)
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        async with self.Session() as session:
            for shop in (0, SHOP, OTHER):
                await set_settings_bulk(session, {ENABLED_KEY: "1"}, reseller_id=shop)
            session.add(BotUser(id=600, telegram_id=990600, referral_code="c600", reseller_id=SHOP))
            await session.commit()
        clear_settings_cache()

    def app(self, staff: dict) -> FastAPI:
        app = FastAPI()

        async def db():
            async with self.Session() as session:
                yield session

        def require_perm(perm: str):
            async def guard():
                if not can_shop(authz_from_staff(staff), perm):
                    raise HTTPException(status_code=403)
                return staff

            return guard

        register_outage_pages(app, render=_render, require_perm=require_perm, get_db=db)
        return app

    async def call(self, staff: dict, method: str, url: str, **kw) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app(staff))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, url, follow_redirects=False, **kw)

    async def report(self, name: str = "🇩🇪 آلمان") -> list[OutageIncident]:
        async with self.Session() as session:
            await outage_reports.submit_report(
                session, user_id=600, shop_id=SHOP, draft=ReportDraft({7: name}, ("irancell",), "thr")
            )
            return list(await session.scalars(select(OutageIncident).order_by(OutageIncident.id)))


class ScopeTests(OutagePageCase):
    def test_scope_comes_from_the_session(self) -> None:
        self.assertIsNone(outage_scope(OWNER).reseller_id)
        self.assertEqual(outage_scope(SHOP_STAFF).reseller_id, SHOP)
        self.assertIsNone(outage_scope({"role": "admin", "permissions": []}))

    def test_the_page_is_no_longer_a_row_of_the_customer_area(self) -> None:
        for staff, tabs in ((OWNER, SETTINGS_TABS), (VIEW_ONLY, RESELLER_SETTINGS_TABS)):
            groups = group_settings_tabs(tabs_with_page_tabs(tabs, staff), "links", area="customer")
            self.assertNotIn(OUTAGE_PAGE, [tab.href for g in groups for tab in g.tabs], staff)

    def test_support_tabs_follow_the_permissions(self) -> None:
        self.assertEqual((support_tabs(OWNER).tickets, support_tabs(OWNER).outage), (True, True))
        self.assertTrue(support_tabs(SHOP_STAFF).has_strip)
        self.assertFalse(support_tabs(NO_PERMISSION).outage)
        self.assertFalse(support_tabs(VIEW_ONLY).tickets)
        self.assertFalse(support_tabs(NO_PERMISSION).has_strip)
        self.assertFalse(support_tabs({"role": "pg_staff", "permissions": []}).outage)

    def test_sidebar_support_item_leads_to_the_outage_tab_when_that_is_all_the_staff_may_open(self) -> None:
        def support_items(staff: dict, path: str) -> list[tuple[str, bool]]:
            viewer = viewer_from_context(staff, {}, is_owner=staff is OWNER)
            items = [i for sec in build_sidebar(viewer, path=path) for i in sec.items]
            return [(i.href, i.active) for i in items if i.label == "پشتیبانی"]

        self.assertEqual(support_items(OWNER, OUTAGE_PAGE), [("/tickets", True)])
        self.assertEqual(support_items(VIEW_ONLY, OUTAGE_PAGE), [(OUTAGE_PAGE, True)])
        self.assertEqual(support_items(NO_PERMISSION, OUTAGE_PAGE), [])


class PageTests(OutagePageCase):
    async def test_permission_is_required(self) -> None:
        self.assertEqual((await self.call(NO_PERMISSION, "GET", OUTAGE_PAGE)).status_code, 403)
        self.assertEqual((await self.call(NO_PERMISSION, "POST", OUTAGE_PAGE + "/settings", data=SETTINGS)).status_code, 403)

    async def test_shop_sees_its_incident_escaped_and_other_shop_does_not(self) -> None:
        await self.report("<script>x</script>")
        own = await self.call(SHOP_STAFF, "GET", OUTAGE_PAGE)
        self.assertEqual(own.status_code, 200)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", own.text)
        self.assertNotIn("<script>x</script>", own.text)
        other = await self.call(OTHER_STAFF, "GET", OUTAGE_PAGE)
        self.assertNotIn("&lt;script&gt;", other.text)
        self.assertIn("الان قطعی بازی گزارش نشده است", other.text)

    async def test_settings_are_saved_to_the_staff_shop_only(self) -> None:
        response = await self.call(SHOP_STAFF, "POST", OUTAGE_PAGE + "/settings", data=SETTINGS)
        self.assertEqual(response.status_code, 303)
        async with self.Session() as session:
            rows = dict((await session.execute(
                select(ResellerSetting.key, ResellerSetting.value).where(ResellerSetting.reseller_user_id == SHOP)
            )).all())
            other = dict((await session.execute(
                select(ResellerSetting.key, ResellerSetting.value).where(ResellerSetting.reseller_user_id == OTHER)
            )).all())
        self.assertEqual((rows[WINDOW_KEY], rows[THRESHOLD_KEY], rows["outage_provinces"]), ("90", "5", "esf,thr"))
        self.assertEqual(rows["outage_operators"], "irancell,mci")
        self.assertNotIn(WINDOW_KEY, other)

    async def test_invalid_settings_reopen_the_modal_with_the_reason(self) -> None:
        response = await self.call(SHOP_STAFF, "POST", OUTAGE_PAGE + "/settings", data={**SETTINGS, "operators": []})
        self.assertEqual(response.status_code, 400)
        self.assertIn("دست‌کم یک اپراتور", response.text)
        self.assertIn('class="ui-modal ds open"', response.text)

    async def test_page_shows_the_support_tab_strip_only_with_both_tabs(self) -> None:
        both = (await self.call(SHOP_STAFF, "GET", OUTAGE_PAGE)).text
        self.assertIn('aria-label="پشتیبانی"', both)
        self.assertIn('href="/tickets"', both)
        self.assertIn('href="/outage-reports" aria-current="page"', both)
        self.assertNotIn("settings-nav-item", both)

    async def test_view_only_staff_cannot_change_settings(self) -> None:
        response = await self.call(VIEW_ONLY, "POST", OUTAGE_PAGE + "/settings", data=SETTINGS)
        self.assertEqual(response.status_code, 403)
        opener = 'data-modal-open="modal-outage-settings"'
        self.assertNotIn(opener, (await self.call(VIEW_ONLY, "GET", OUTAGE_PAGE)).text)
        self.assertIn(opener, (await self.call(SHOP_STAFF, "GET", OUTAGE_PAGE)).text)

    async def test_resolve_needs_the_same_shop(self) -> None:
        incidents = await self.report()
        shop_incident = next(i for i in incidents if i.reseller_id == SHOP)
        denied = await self.call(OTHER_STAFF, "POST", f"{OUTAGE_PAGE}/{shop_incident.id}/resolve")
        self.assertEqual(denied.status_code, 400)
        done = await self.call(SHOP_STAFF, "POST", f"{OUTAGE_PAGE}/{shop_incident.id}/resolve")
        self.assertEqual((done.status_code, done.headers["location"]), (303, f"{OUTAGE_PAGE}?ok=resolved_notified"))
        bad = await self.call(SHOP_STAFF, "POST", f"{OUTAGE_PAGE}/abc/resolve")
        self.assertEqual(bad.status_code, 400)
        too_large = await self.call(SHOP_STAFF, "POST", f"{OUTAGE_PAGE}/9999999999/resolve")
        self.assertEqual(too_large.status_code, 400)

    async def test_rows_name_the_reporters_and_colour_operator_and_province_tags(self) -> None:
        async with self.Session() as session:
            user = await session.get(BotUser, 600)
            user.full_name = "<i>سارا</i>"
            await session.commit()
        await self.report()
        page = (await self.call(SHOP_STAFF, "GET", OUTAGE_PAGE)).text
        self.assertIn("&lt;i&gt;سارا&lt;/i&gt;", page)
        self.assertNotIn("<i>سارا</i>", page)
        self.assertIn('class="badge og-tag og-op-irancell"', page)
        self.assertIn('class="badge og-tag og-province"', page)
        self.assertIn('aria-controls="og-people-', page)

    async def test_owner_sees_reports_of_every_shop(self) -> None:
        await self.report("هلند")
        page = await self.call(OWNER, "GET", OUTAGE_PAGE)
        self.assertEqual(page.status_code, 200)
        self.assertIn("هلند", page.text)
