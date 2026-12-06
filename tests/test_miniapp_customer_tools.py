"""Mini App customer tools: a service nickname, muting its usage alerts, and the order history."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI, Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.miniapp_orders import register_miniapp_orders
from app.api.miniapp_service_prefs import register_miniapp_service_prefs
from app.db.models import Base, BotUser, Order, Plan, UserService
from app.services.miniapp_shop import MiniScope
from app.services.service_preferences import DISPLAY_NAME_MAX, clean_display_name, set_display_name
from app.services.service_scope import search_customer_services
from app.services.users import reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

ROOT = Path(__file__).resolve().parents[1]
CUSTOMER, OTHER, SHOP = 1, 2, 3


class DisplayNameCleaningTests(unittest.TestCase):
    def test_bidi_overrides_and_control_characters_are_dropped_but_persian_joiners_stay(self) -> None:
        self.assertEqual(clean_display_name("‮goodbye‬\x00 phone"), "goodbye phone")
        self.assertEqual(clean_display_name("گوشی‌من"), "گوشی‌من")

    def test_spaces_collapse_and_an_empty_name_clears(self) -> None:
        self.assertEqual(clean_display_name("  my   laptop \n"), "my laptop")
        for empty in (None, "", "   ", "‏‎"):
            with self.subTest(empty=empty):
                self.assertIsNone(clean_display_name(empty))

    def test_too_long_or_non_text_names_are_refused(self) -> None:
        self.assertEqual(clean_display_name("a" * DISPLAY_NAME_MAX), "a" * DISPLAY_NAME_MAX)
        for bad in ("a" * (DISPLAY_NAME_MAX + 1), 5, True, ["x"], {"x": 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                clean_display_name(bad)


class CustomerToolsRouteTests(unittest.IsolatedAsyncioTestCase):
    caller_id = CUSTOMER
    scope_shop: int | None = None

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)()
        self.session.add_all([
            BotUser(id=CUSTOMER, telegram_id=101, referral_code="a", role="user"),
            BotUser(id=OTHER, telegram_id=102, referral_code="b", role="user"),
            BotUser(id=SHOP, telegram_id=103, referral_code="s", role="reseller"),
        ])
        await self.session.flush()
        self.session.add(Plan(id=1, name="ماهانه <b>", price=1000))
        self.session.add_all([
            UserService(id=10, bot_user_id=CUSTOMER, pg_user_id=110, pg_username="mine"),
            UserService(id=11, bot_user_id=CUSTOMER, pg_user_id=111, pg_username="shop-sold", shop_id=SHOP),
            UserService(id=20, bot_user_id=OTHER, pg_user_id=120, pg_username="theirs"),
        ])
        await self.session.commit()
        self.shop_token = set_shop_reseller_id(None)

        async def load_user(_session, request: Request) -> BotUser:
            request.state.mini_scope = MiniScope(shop_id=self.scope_shop)
            return await self.session.scalar(select(BotUser).where(BotUser.id == self.caller_id))

        self.patches = [
            patch("app.api.miniapp_service_prefs.load_mini_user", AsyncMock(side_effect=load_user)),
            patch("app.api.miniapp_orders.load_mini_user", AsyncMock(side_effect=load_user)),
        ]
        for p in self.patches:
            p.start()
        app = FastAPI()

        async def get_db():
            yield self.session

        register_miniapp_service_prefs(app, get_db=get_db)
        register_miniapp_orders(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        for p in reversed(self.patches):
            p.stop()
        reset_shop_reseller_id(self.shop_token)
        await self.session.close()
        await self.engine.dispose()

    async def stored(self, service_id: int) -> UserService:
        self.session.expire_all()
        return await self.session.get(UserService, service_id)

    async def name(self, service_id: int, name: object) -> httpx.Response:
        return await self.client.post(f"/api/mini/service/{service_id}/name", json={"name": name})

    async def alerts(self, service_id: int, enabled: object) -> httpx.Response:
        return await self.client.post(f"/api/mini/service/{service_id}/alerts", json={"enabled": enabled})

    async def test_the_owner_names_a_service_and_an_empty_name_clears_it(self) -> None:
        response = await self.name(10, "  گوشی  مامان ")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertEqual(response.json()["display_name"], "گوشی مامان")
        self.assertEqual((await self.stored(10)).display_name, "گوشی مامان")
        response = await self.name(10, "")
        self.assertEqual((response.status_code, response.json()["display_name"]), (200, None))
        self.assertIsNone((await self.stored(10)).display_name)

    async def test_a_name_saved_by_the_customer_is_found_by_the_service_search(self) -> None:
        await self.name(10, "Laptop")
        found = await search_customer_services(self.session, CUSTOMER, None, "lap", limit=5)
        self.assertEqual([s.id for s in found], [10])

    async def test_another_customers_or_another_shops_service_cannot_be_named_or_muted(self) -> None:
        for service_id in (20, 11, 999, 0, 2**31):
            with self.subTest(service_id=service_id):
                self.assertEqual((await self.name(service_id, "x")).status_code, 404)
                self.assertEqual((await self.alerts(service_id, False)).status_code, 404)
        self.assertEqual(((await self.stored(20)).display_name, (await self.stored(20)).alerts_muted), (None, False))
        self.assertEqual(((await self.stored(11)).display_name, (await self.stored(11)).alerts_muted), (None, False))

    async def test_a_too_long_name_or_a_bad_body_is_refused_and_nothing_changes(self) -> None:
        self.assertEqual((await self.name(10, "a" * (DISPLAY_NAME_MAX + 1))).status_code, 400)
        self.assertEqual((await self.name(10, 7)).status_code, 400)
        bad_json = await self.client.post("/api/mini/service/10/name", content=b"[1]", headers={"content-type": "application/json"})
        self.assertEqual(bad_json.status_code, 400)
        self.assertIsNone((await self.stored(10)).display_name)

    async def test_alerts_turn_off_and_back_on_and_only_a_boolean_is_accepted(self) -> None:
        response = await self.alerts(10, False)
        self.assertEqual((response.status_code, response.json()["alerts_muted"]), (200, True))
        self.assertTrue((await self.stored(10)).alerts_muted)
        for bad in ("false", 0, None, 1):
            with self.subTest(bad=bad):
                self.assertEqual((await self.alerts(10, bad)).status_code, 400)
        self.assertTrue((await self.stored(10)).alerts_muted)
        response = await self.alerts(10, True)
        self.assertEqual((response.status_code, response.json()["alerts_muted"]), (200, False))
        self.assertFalse((await self.stored(10)).alerts_muted)

    async def test_a_service_that_changed_hands_after_the_check_is_left_alone(self) -> None:
        with self.assertRaises(LookupError):
            await set_display_name(self.session, user_id=OTHER, service_id=10, raw="stolen")
        self.assertIsNone((await self.stored(10)).display_name)

    async def add_orders(self) -> None:
        self.session.add_all([
            Order(id=1, user_id=CUSTOMER, plan_id=1, amount=1000, status="completed"),
            Order(id=2, user_id=OTHER, plan_id=1, amount=2000, status="completed"),
            Order(id=3, user_id=CUSTOMER, plan_id=1, amount=3000, status="completed", reseller_id=SHOP),
            *[Order(id=10 + i, user_id=CUSTOMER, plan_id=1, amount=100 + i, status="pending") for i in range(12)],
        ])
        await self.session.commit()

    async def test_orders_list_only_the_customers_own_platform_orders_newest_first_in_pages(self) -> None:
        await self.add_orders()
        first = await self.client.get("/api/mini/orders")
        self.assertEqual(first.status_code, 200)
        body = first.json()
        ids = [item["id"] for item in body["items"]]
        self.assertEqual(ids, sorted(ids, reverse=True))
        self.assertIsNotNone(body["next_before"])
        seen = list(ids)
        cursor = body["next_before"]
        while cursor:
            page = (await self.client.get(f"/api/mini/orders?before={cursor}")).json()
            seen += [item["id"] for item in page["items"]]
            cursor = page["next_before"]
        self.assertEqual(sorted(seen), [1, *range(10, 22)])
        self.assertEqual(body["items"][0]["plan_name"], "ماهانه <b>")

    async def test_a_bad_cursor_is_refused(self) -> None:
        for bad in ("0", "-1", "abc", str(2**31)):
            with self.subTest(bad=bad):
                self.assertEqual((await self.client.get(f"/api/mini/orders?before={bad}")).status_code, 422)


class ShopCustomerToolsRouteTests(CustomerToolsRouteTests):
    """The same routes in the shop's own Mini App: only that shop's services and orders."""

    scope_shop = SHOP

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        reset_shop_reseller_id(self.shop_token)
        self.shop_token = set_shop_reseller_id(SHOP)

    async def test_the_owner_names_a_service_and_an_empty_name_clears_it(self) -> None:
        self.assertEqual((await self.name(10, "x")).status_code, 404)
        response = await self.name(11, "گوشی")
        self.assertEqual((response.status_code, response.json()["display_name"]), (200, "گوشی"))

    async def test_a_name_saved_by_the_customer_is_found_by_the_service_search(self) -> None:
        await self.name(11, "Laptop")
        self.assertEqual([s.id for s in await search_customer_services(self.session, CUSTOMER, SHOP, "lap", limit=5)], [11])
        self.assertEqual(await search_customer_services(self.session, CUSTOMER, None, "lap", limit=5), [])

    async def test_another_customers_or_another_shops_service_cannot_be_named_or_muted(self) -> None:
        for service_id in (10, 20, 999):
            with self.subTest(service_id=service_id):
                self.assertEqual((await self.name(service_id, "x")).status_code, 404)
                self.assertEqual((await self.alerts(service_id, False)).status_code, 404)
        self.assertEqual(((await self.stored(10)).display_name, (await self.stored(10)).alerts_muted), (None, False))

    async def test_a_too_long_name_or_a_bad_body_is_refused_and_nothing_changes(self) -> None:
        self.assertEqual((await self.name(11, "a" * (DISPLAY_NAME_MAX + 1))).status_code, 400)
        self.assertIsNone((await self.stored(11)).display_name)

    async def test_alerts_turn_off_and_back_on_and_only_a_boolean_is_accepted(self) -> None:
        self.assertEqual((await self.alerts(11, False)).json()["alerts_muted"], True)
        self.assertEqual((await self.alerts(11, "no")).status_code, 400)
        self.assertTrue((await self.stored(11)).alerts_muted)

    async def test_orders_list_only_the_customers_own_platform_orders_newest_first_in_pages(self) -> None:
        await self.add_orders()
        body = (await self.client.get("/api/mini/orders")).json()
        self.assertEqual(([item["id"] for item in body["items"]], body["next_before"]), ([3], None))


class ServicePreferencesMigrationTests(unittest.TestCase):
    def test_upgrade_twice_then_downgrade_keeps_existing_services(self) -> None:
        import sqlalchemy as sa
        from alembic.migration import MigrationContext
        from alembic.operations import Operations

        spec = importlib.util.spec_from_file_location(
            "service_prefs_migration", ROOT / "alembic/versions/0161_service_nickname_alert_mute.py"
        )
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE user_services (id INTEGER PRIMARY KEY, pg_username TEXT)"))
            conn.execute(text("INSERT INTO user_services VALUES (1, 'old-service')"))
            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                migration.upgrade()
                row = conn.execute(text("SELECT pg_username, display_name, alerts_muted FROM user_services")).one()
                self.assertEqual(tuple(row), ("old-service", None, False))
                migration.downgrade()
                migration.downgrade()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("user_services")}
                self.assertEqual(columns, {"id", "pg_username"})
                self.assertEqual(conn.execute(text("SELECT pg_username FROM user_services")).scalar(), "old-service")
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
