"""The «دلخواه» pane of the plan modal: choose the whole shop or a category, and save only the custom plan."""

from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.requests import Request

from app.api.category_sales_pages import register_category_sales_pages
from app.db.models import Base, BotUser, PlanCategory, PlanCategorySales
from app.services.category_sales import CUSTOM_POSITIONS, custom_terms
from app.services.category_sales_admin import (
    STATUS_OFF,
    category_custom_views,
    parse_category_sales_form,
    save_category_sales,
)
from app.services.trial_offer import PLACEMENT_LABELS as TRIAL_PLACEMENT_LABELS
from tests.postgres_support import add_rows, scoped_async_engine

SHOP = 42
OTHER_SHOP = 77
TIERS = json.dumps([{"min": 5, "percent": 10}])


class _ShopCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=SHOP, telegram_id=9042, referral_code="s42", role="reseller"),
                BotUser(id=OTHER_SHOP, telegram_id=9077, referral_code="s77", role="reseller"),
                PlanCategory(id=1, name="اقتصادی", audience="users", owner_reseller_id=SHOP, is_active=True),
                PlanCategory(id=2, name="ویژه", audience="users", owner_reseller_id=SHOP, is_active=True),
                PlanCategory(id=3, name="خاموش", audience="users", owner_reseller_id=SHOP, is_active=False),
                PlanCategory(id=4, name="همکار", audience="resellers", owner_reseller_id=SHOP, is_active=True),
                PlanCategory(id=5, name="دیگری", audience="users", owner_reseller_id=OTHER_SHOP, is_active=True),
                PlanCategorySales(category_id=1, custom_enabled=True, custom_position="top",
                                  wholesale_min_qty=5, wholesale_max_qty=50, wholesale_tiers=TIERS),
                PlanCategorySales(category_id=5, custom_enabled=True, custom_template_id=8),
            ])
            await session.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()


class CustomPartSaveTests(_ShopCase):
    async def test_saving_the_custom_part_keeps_the_categorys_wholesale_terms(self) -> None:
        form = {"part": "custom", "custom_enabled": "1", "custom_position": "bottom", "custom_price_per_gb": "900",
                "wholesale_min_qty": "1", "wholesale_own_tiers": "1", "tier_min_1": "2", "tier_pct_1": "50"}
        async with self.Session() as session:
            category = await session.get(PlanCategory, 1)
            await save_category_sales(session, category, parse_category_sales_form(form, group_ids=[]))
            row = await session.get(PlanCategorySales, 1)
        self.assertEqual((row.custom_position, row.custom_price_per_gb), ("bottom", 900))
        self.assertEqual((row.wholesale_min_qty, row.wholesale_max_qty, row.wholesale_tiers), (5, 50, TIERS))

    async def test_the_full_form_still_replaces_the_wholesale_terms(self) -> None:
        async with self.Session() as session:
            category = await session.get(PlanCategory, 1)
            await save_category_sales(session, category, parse_category_sales_form({}, group_ids=[]))
            row = await session.get(PlanCategorySales, 1)
        self.assertEqual((row.wholesale_min_qty, row.wholesale_tiers), (None, None))

    async def test_views_offer_the_active_users_categories_with_their_state_in_one_query(self) -> None:
        async with self.Session() as session:
            from app.services.plan_categories import list_categories

            categories = await list_categories(session, {"role": "reseller", "bot_user_id": SHOP})
            statements: list[str] = []

            def listener(_conn, _cursor, statement, *_rest) -> None:
                statements.append(statement)

            event.listen(self.engine.sync_engine, "before_cursor_execute", listener)
            try:
                views = await category_custom_views(session, categories)
            finally:
                event.remove(self.engine.sync_engine, "before_cursor_execute", listener)
        self.assertEqual([(v.category.id, v.status) for v in views], [(1, "روشن · بالا"), (2, STATUS_OFF)])
        self.assertEqual(len(statements), 1)


class PaneRouteTests(_ShopCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.staff = {"role": "reseller", "bot_user_id": SHOP}

        async def get_db():
            async with self.Session() as session:
                yield session

        app = FastAPI()
        register_category_sales_pages(
            app, render=lambda *_: HTMLResponse("ok"), require_perm=lambda _key: (lambda: self.staff), get_db=get_db,
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        for target in ("get_all_settings", "assert_custom_plan_range_within_limits"):
            patcher = patch(f"app.api.category_sales_pages.{target}", AsyncMock(return_value={}))
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await super().asyncTearDown()

    async def test_a_save_from_the_pane_returns_to_the_plans_list(self) -> None:
        response = await self.client.post(
            "/plans/categories/2/sales", data={"part": "custom", "back": "plans", "custom_enabled": "1"},
        )
        self.assertTrue(response.headers["location"].startswith("/plans?ok="))
        bad = await self.client.post("/plans/categories/2/sales", data={"part": "custom", "back": "plans", "custom_max_gb": "-1"})
        self.assertTrue(bad.headers["location"].startswith("/plans?err="))

    async def test_an_unknown_back_value_is_never_followed(self) -> None:
        response = await self.client.post(
            "/plans/categories/2/sales", data={"back": "https://evil.example", "custom_enabled": "1"},
        )
        self.assertTrue(response.headers["location"].startswith("/plans/categories/2/sales?ok="))

    async def test_another_shops_category_is_refused_from_the_pane(self) -> None:
        response = await self.client.post(
            "/plans/categories/5/sales", data={"part": "custom", "back": "plans", "custom_enabled": "0"},
        )
        self.assertIn("err=", response.headers["location"])
        async with self.Session() as session:
            self.assertTrue((await session.get(PlanCategorySales, 5)).custom_enabled)


class PlansPagePaneTests(unittest.TestCase):
    def _html(self, views: list) -> str:
        from app.api.app import render  # the app module is heavy; only these tests need it

        request = Request({
            "type": "http", "asgi": {"version": "3"}, "http_version": "1.1", "method": "GET", "scheme": "https",
            "path": "/plans", "raw_path": b"/plans", "query_string": b"", "headers": [(b"host", b"x.test")],
            "client": ("127.0.0.1", 1), "server": ("x.test", 443), "state": {},
        })
        ctx = {
            "staff": {"role": "owner", "username": "admin"}, "plans": [], "plan_categories": [],
            "plan_category_map": {}, "service_addon_packs": [], "category_linked_plans": {}, "values": {},
            "reseller_plans": [], "templates": [{"id": 10, "name": "Monthly"}], "groups": [{"id": 1, "name": "Main"}],
            "gift_codes": [], "is_platform_admin": True, "trial_placement_labels": TRIAL_PLACEMENT_LABELS,
            "custom_scope_views": views, "custom_position_labels": CUSTOM_POSITIONS,
            "shop_custom_terms": custom_terms({}),
        }
        return render(request, "plans.html", ctx).body.decode("utf-8")

    def test_each_category_gets_a_chip_and_its_own_custom_form(self) -> None:
        row = SimpleNamespace(
            custom_enabled=True, custom_position="top", custom_price_per_gb=900, custom_price_per_day=None,
            custom_min_gb=None, custom_max_gb=None, custom_min_days=None, custom_max_days=None,
            custom_template_id=10, custom_group_ids=None,
        )
        views = [SimpleNamespace(category=SimpleNamespace(id=7, name="<b>ویژه</b>"), row=row, status="روشن · بالا")]
        html = self._html(views)
        self.assertIn('id="custom-scope"', html)
        self.assertIn('data-value="7"', html)
        self.assertIn("روشن · بالا", html)
        self.assertIn('action="/plans/categories/7/sales"', html)
        self.assertIn('name="part" value="custom"', html)
        self.assertIn('id="cc7-position"', html)
        self.assertIn('value="900"', html)
        self.assertIn("&lt;b&gt;ویژه", html)
        self.assertNotIn("<b>ویژه", html)
        pane_form = html.split('id="cat-custom-form-7"')[1].split("</form>")[0]
        self.assertNotIn("wholesale", pane_form)

    def test_without_categories_the_pane_is_the_shop_form_alone(self) -> None:
        html = self._html([])
        self.assertNotIn('id="custom-scope"', html)
        self.assertIn('id="custom-plan-form"', html)


if __name__ == "__main__":
    unittest.main()
