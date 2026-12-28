"""«فروشگاه», «تنظیمات» and PasarGuard's «ساختار» are lists of links: each viewer gets exactly the pages their own
routes open, and a row's state counts only the viewer's own shop."""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Plan, ResellerApplication, ResellerApplicationStatus, ResellerPlan
from app.services.nav_areas import PG_STRUCTURE_HREF, SETTINGS_LIST_HREF, STORE_HREF, build_areas, store_sections
from app.services.panel_nav import CHILD_PLANS_HREF, NavItem, NavSection, build_sidebar, viewer_from_context
from app.services.resellers import count_waiting_applications
from tests.test_tools_area import ROW_HREF, ToolsAreaHarness
from tests.test_update_owner_only import OWNER_SESSION, SHOP_SESSION


class ListPageTests(ToolsAreaHarness):
    async def rows_of(self, session_payload: dict, path: str) -> list[str]:
        response = await self.get(session_payload, path)
        self.assertEqual(response.status_code, 200, path)
        return [href.replace("&amp;", "&") for href in ROW_HREF.findall(response.text)]

    async def assert_rows_open(self, session_payload: dict, path: str) -> list[str]:
        rows = await self.rows_of(session_payload, path)
        self.assertEqual(len(rows), len(set(rows)), "a page is listed once")
        for href in rows:
            with self.subTest(list=path, href=href):
                self.assertEqual((await self.get(session_payload, href)).status_code, 200)
        return rows

    async def test_every_row_the_owner_sees_opens(self) -> None:
        store = await self.assert_rows_open(OWNER_SESSION, STORE_HREF)
        self.assertLessEqual({"/plans", "/plans?tab=resellers", "/marketing", "/catalog-discounts", "/broadcast"}, set(store))
        settings = await self.assert_rows_open(OWNER_SESSION, SETTINGS_LIST_HREF)
        self.assertLessEqual({"/settings", "/settings?tab=customer", "/settings?tab=system", "/tools"}, set(settings))

    async def test_a_shop_sees_only_what_its_permissions_open(self) -> None:
        await self.grant_shop("dashboard", "plans", "shop_settings")
        store = await self.assert_rows_open(SHOP_SESSION, STORE_HREF)
        self.assertIn("/plans", store)
        for refused in ("/plans?tab=resellers", "/cashback", "/marketing"):
            self.assertNotIn(refused, store)
        settings = await self.assert_rows_open(SHOP_SESSION, SETTINGS_LIST_HREF)
        self.assertIn("/shop-settings", settings)
        self.assertFalse([href for href in settings if href.startswith("/settings")])

    async def test_a_shop_without_any_store_page_is_refused(self) -> None:
        await self.grant_shop("dashboard", "support")
        self.assertEqual((await self.get(SHOP_SESSION, STORE_HREF)).status_code, 403)
        home = (await self.get(SHOP_SESSION, "/dashboard")).text
        self.assertNotIn(f'href="{STORE_HREF}"', home)

    async def test_the_pasarguard_structure_is_closed_to_a_shop(self) -> None:
        await self.grant_shop("dashboard", "plans")
        self.assertEqual((await self.get(SHOP_SESSION, PG_STRUCTURE_HREF)).status_code, 403)

    async def test_a_row_counts_only_the_plans_of_its_own_shop(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            common = {"price": 1000, "duration_days": 30, "data_limit_gb": 10, "is_active": True}
            session.add_all([Plan(name="a", **common), Plan(name="b", **common), Plan(name="c", owner_reseller_id=5, **common)])
            await session.commit()
        await self.grant_shop("dashboard", "plans")
        for payload, value in ((OWNER_SESSION, "۲ روشن"), (SHOP_SESSION, "۱ روشن")):
            page = (await self.get(payload, STORE_HREF)).text
            row = page.split('<a class="hub-row" href="/plans">', 1)[1].split("</a>", 1)[0]
            self.assertIn(f'<span class="hub-value">{value}</span>', row)

    async def test_the_plans_for_sub_representatives_need_the_right_and_the_plans_permission(self) -> None:
        nav = build_areas((NavSection("", "", "", (NavItem("plans", "پلن‌ها", "/plans", "plans", False),)),))
        for child_plans in (True, False):
            rows = [row.href for section in store_sections(nav, (), child_plans=child_plans) for row in section.rows]
            self.assertEqual(CHILD_PLANS_HREF in rows, child_plans)
        for permissions, lit in ((["dashboard", "plans"], "plans"), (["dashboard"], "my_resellers")):
            viewer = replace(viewer_from_context({"role": "principal", "permissions": permissions}, {}, is_owner=False), can_add_representative=True)
            sections = build_sidebar(viewer, path=CHILD_PLANS_HREF)
            self.assertEqual([item.key for section in sections for item in section.items if item.active], [lit])

    async def test_only_requests_that_wait_are_counted(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add(ResellerPlan(id=1, name="p", price=0))
            await session.flush()
            for status in (ResellerApplicationStatus.AWAITING_APPROVAL, ResellerApplicationStatus.APPROVED, ResellerApplicationStatus.REJECTED):
                session.add(ResellerApplication(user_id=5, plan_id=1, status=status.value))
            await session.commit()
            self.assertEqual(await count_waiting_applications(session), 1)
