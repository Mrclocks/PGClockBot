"""Panel routes of a category's sales settings: the shop comes from the signed-in staff."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from starlette.requests import Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.category_sales_pages import register_category_sales_pages
from app.services.category_sales import CUSTOM_POSITIONS, custom_terms
from app.db.models import Base, BotUser, Order, Plan, PlanCategory, PlanCategorySales, UserService
from tests.postgres_support import add_rows, scoped_async_engine

SHOP = 42
OTHER_SHOP = 77
PAGE = "app.api.category_sales_pages"


def _reseller(shop: int) -> dict:
    return {"role": "reseller", "bot_user_id": shop}


class CategorySalesRouteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            await add_rows(session, [
                BotUser(id=SHOP, telegram_id=9042, referral_code="s42", role="reseller"),
                BotUser(id=OTHER_SHOP, telegram_id=9077, referral_code="s77", role="reseller"),
                BotUser(id=1, telegram_id=9001, referral_code="buyer", reseller_id=OTHER_SHOP),
                PlanCategory(id=1, name="اقتصادی", audience="users", owner_reseller_id=SHOP, is_active=True),
                PlanCategory(id=2, name="همکار", audience="resellers", owner_reseller_id=SHOP, is_active=True),
                PlanCategory(id=3, name="دیگری", audience="users", owner_reseller_id=OTHER_SHOP, is_active=True),
                Plan(id=5, name="پلن دلخواه", price=1, duration_days=1, data_limit_gb=1,
                     owner_reseller_id=OTHER_SHOP, is_active=False),
                Order(id=5, user_id=1, plan_id=5, reseller_id=OTHER_SHOP, amount=1, status="paid", note="custom"),
                UserService(bot_user_id=1, plan_id=5, pg_username="svc5"),
            ])
            await session.commit()
        self.staff = _reseller(SHOP)
        self.rendered: list[tuple[str, dict]] = []

        async def get_db():
            async with self.Session() as session:
                yield session

        def render(_request, template: str, ctx: dict) -> HTMLResponse:
            self.rendered.append((template, ctx))
            return HTMLResponse("ok")

        app = FastAPI()
        register_category_sales_pages(
            app, render=render, require_perm=lambda _key: (lambda: self.staff), get_db=get_db,
        )
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        for target, value in (
            ("get_all_settings", AsyncMock(return_value={})),
            ("load_pg_plan_options", AsyncMock(return_value=([], [], None))),
            ("assert_custom_plan_range_within_limits", AsyncMock()),
        ):
            patcher = patch(f"{PAGE}.{target}", value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()

    async def _row(self, category_id: int) -> PlanCategorySales | None:
        async with self.Session() as session:
            return await session.get(PlanCategorySales, category_id)

    async def test_save_stores_the_shops_own_category(self) -> None:
        response = await self.client.post(
            "/plans/categories/1/sales", data={"custom_enabled": "1", "custom_position": "top"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertIn("ok=", response.headers["location"])
        row = await self._row(1)
        self.assertTrue(row.custom_enabled)
        self.assertEqual(row.custom_position, "top")

    async def test_another_shops_and_reseller_categories_are_not_reachable(self) -> None:
        for category_id in (3, 2, 999):
            with self.subTest(category_id=category_id):
                saved = await self.client.post(f"/plans/categories/{category_id}/sales", data={"custom_enabled": "1"})
                self.assertTrue(saved.headers["location"].startswith("/plans?err="))
                page = await self.client.get(f"/plans/categories/{category_id}/sales")
                self.assertTrue(page.headers["location"].startswith("/plans?err="))
                adopted = await self.client.post(f"/plans/categories/{category_id}/adopt-custom")
                self.assertTrue(adopted.headers["location"].startswith("/plans?err="))
                self.assertIsNone(await self._row(category_id))
        self.assertEqual(self.rendered, [])
        async with self.Session() as session:
            self.assertIsNone(await session.scalar(select(Plan.category_id).where(Plan.id == 5)))

    async def test_adopt_in_own_category_leaves_another_shops_services(self) -> None:
        response = await self.client.post("/plans/categories/1/adopt-custom")
        self.assertIn("ok=", response.headers["location"])
        async with self.Session() as session:
            self.assertIsNone(await session.scalar(select(Plan.category_id).where(Plan.id == 5)))

    async def test_template_the_staff_role_cannot_use_is_refused(self) -> None:
        with patch(f"{PAGE}.plan_template_denial", return_value="دسترسی ندارید"):
            response = await self.client.post(
                "/plans/categories/1/sales", data={"link_mode": "template", "custom_template_id": "9"},
            )
        self.assertIn("err=", response.headers["location"])
        self.assertIsNone(await self._row(1))

    async def test_invalid_number_is_refused_without_saving(self) -> None:
        response = await self.client.post("/plans/categories/1/sales", data={"custom_price_per_gb": "-5"})
        self.assertIn("err=", response.headers["location"])
        self.assertIsNone(await self._row(1))

    async def test_page_renders_the_category_settings(self) -> None:
        response = await self.client.get("/plans/categories/1/sales")
        self.assertEqual(response.status_code, 200)
        template, ctx = self.rendered[0]
        self.assertEqual(template, "category_sales.html")
        self.assertEqual(ctx["category"].id, 1)
        self.assertEqual(ctx["legacy_count"], 0)


class CategorySalesTemplateTests(unittest.TestCase):
    def _render(self, **overrides: object) -> str:
        from app.api.app import templates  # the app module is heavy; only this test needs it

        row = SimpleNamespace(
            custom_enabled=True, custom_position="top", custom_price_per_gb=5, custom_price_per_day=None,
            custom_min_gb=None, custom_max_gb=None, custom_min_days=None, custom_max_days=None,
            custom_template_id=None, custom_group_ids="2", wholesale_min_qty=None, wholesale_max_qty=None,
            wholesale_tiers='[{"min": 2, "percent": 5}]',
        )
        ctx = {
            "request": Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""}),
            "staff": {"role": "owner", "username": "admin"},
            "category": SimpleNamespace(id=4, name="<b>ویژه</b>"),
            "row": row, "values": {}, "templates": [{"id": 1, "name": "t"}], "groups": [{"id": 2, "name": "g"}],
            "pg_error": None, "pg_template_only": False, "selected_groups": ["2"],
            "position_labels": CUSTOM_POSITIONS, "tier_rows": [{"min": 2, "percent": 5}] + [{}] * 4,
            "shop_custom": custom_terms({}), "shop_min_qty": "۱", "shop_max_qty": "۵",
            "legacy_count": 3, "flash_ok": None, "flash_err": None, "csrf_token": "tok",
        }
        ctx.update(overrides)
        return templates.env.get_template("category_sales.html").render(**ctx)

    def test_saved_values_are_selected_and_the_name_is_escaped(self) -> None:
        html = self._render()
        self.assertIn('value="top" selected', html)
        self.assertIn('value="groups" selected', html)
        self.assertIn("&lt;b&gt;ویژه", html)
        self.assertNotIn("<b>ویژه", html)
        self.assertIn('/plans/categories/4/adopt-custom', html)

    def test_template_only_role_is_not_offered_groups_and_nothing_to_adopt_has_no_form(self) -> None:
        html = self._render(pg_template_only=True, legacy_count=0)
        self.assertNotIn('data-value="groups"', html)
        self.assertNotIn("adopt-custom", html)


if __name__ == "__main__":
    unittest.main()
