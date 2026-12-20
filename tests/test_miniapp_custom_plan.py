"""Mini App custom plan: the bot's rules, quote = charge, pay once, isolation and the category plans."""

from __future__ import annotations

import asyncio
import secrets
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.miniapp_codes import register_miniapp_codes
from app.api.miniapp_custom_plan import register_miniapp_custom_plan
from app.api.miniapp_feeds import catalog_plans_payload
from app.db.models import (
    Base,
    BotUser,
    CatalogDiscount,
    DiscountCode,
    Order,
    Plan,
    PlanCategory,
    PlanCategorySales,
    ResellerSetting,
    WalletTransaction,
)
from app.services import discount_checkout
from app.services.custom_plan_offer import OPEN_CUSTOM_CHECKOUT_LIMIT, custom_plan_offers
from app.services.users import _SETTINGS_CACHE, reset_shop_reseller_id, set_shop_reseller_id
from tests.postgres_support import add_rows, scoped_async_engine

SHOP = 3
# 10 GB × 1000 + 30 days × 500
PRICE_10GB_30D = 25_000


class MiniAppCustomPlanTestCase(unittest.IsolatedAsyncioTestCase):
    caller_id = 1

    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.session = self.Session()
        await add_rows(self.session, [
            BotUser(id=1, telegram_id=101, referral_code="a", role="user", wallet_balance=100_000),
            BotUser(id=2, telegram_id=102, referral_code="b", role="user", wallet_balance=100_000),
            BotUser(id=SHOP, telegram_id=103, referral_code="shop3", role="reseller"),
            Plan(id=1, name="monthly", price=100_000, duration_days=30, data_limit_gb=50),
            Plan(id=2, name="shop plan", price=100_000, duration_days=30, data_limit_gb=50, owner_reseller_id=SHOP),
            DiscountCode(id=1, code="OFF20", percent=20, max_uses=5),
        ])
        await self.session.commit()
        _SETTINGS_CACHE.clear()
        self.shop_token = set_shop_reseller_id(None)
        discount_checkout._failures.clear()
        self.settings = {
            "pay_wallet_enabled": "1", "pay_discount_enabled": "1",
            "custom_plan_enabled": "1", "custom_plan_group_ids": "5",
            "custom_plan_price_per_gb": "1000", "custom_plan_price_per_day": "500",
            "custom_plan_min_gb": "1", "custom_plan_max_gb": "100",
            "custom_plan_min_days": "1", "custom_plan_max_days": "60",
        }

        async def load_user(session, _request):
            return await session.scalar(select(BotUser).where(BotUser.id == self.caller_id))

        async def settings(*_args, **_kwargs):
            return dict(self.settings)

        self.patches = [
            patch("app.api.miniapp_codes.load_mini_user", AsyncMock(side_effect=load_user)),
            patch("app.api.miniapp_custom_plan.load_mini_user", AsyncMock(side_effect=load_user)),
            patch("app.api.miniapp_pages.assert_mini_force_join", AsyncMock()),
            patch("app.api.miniapp_pages.get_all_settings", AsyncMock(side_effect=settings)),
            patch("app.api.miniapp_feeds.get_all_settings", AsyncMock(side_effect=settings)),
            patch("app.services.users.get_all_settings", AsyncMock(side_effect=settings)),
            patch("app.services.orders.require_purchase_contact", AsyncMock()),
            # Delivery to the panel is not under test: stop once the wallet is debited.
            patch("app.services.orders._resume_paid_wallet_order", AsyncMock(side_effect=lambda s, o, u, **_kw: o)),
        ]
        for p in self.patches:
            p.start()
        app = FastAPI()

        async def get_db():
            async with self.Session() as session:
                yield session

        register_miniapp_codes(app, get_db=get_db)
        register_miniapp_custom_plan(app, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        for p in reversed(self.patches):
            p.stop()
        reset_shop_reseller_id(self.shop_token)
        await self.session.close()
        await self.engine.dispose()

    async def quote(self, **params) -> httpx.Response:
        return await self.client.get("/api/mini/custom-plan/quote", params={"gb": 10, "days": 30, **params})

    async def checkout(self, **extra) -> httpx.Response:
        body = {"gb": 10, "days": 30, "price": PRICE_10GB_30D, **extra}
        return await self.client.post("/api/mini/custom-plan/checkout", json=body)

    async def wallet(self, user_id: int = 1) -> int:
        self.session.expire_all()
        return int((await self.session.get(BotUser, user_id)).wallet_balance or 0)

    async def order_count(self) -> int:
        return int(await self.session.scalar(select(func.count()).select_from(Order)))


class CustomPlanQuoteTests(MiniAppCustomPlanTestCase):
    async def test_quote_uses_the_shop_prices_per_gb_and_day(self) -> None:
        response = await self.quote()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["price"], PRICE_10GB_30D)
        self.assertIsNone(response.json()["original_price"])

    async def test_catalog_discount_for_custom_plans_is_quoted_and_charged(self) -> None:
        await add_rows(self.session, [CatalogDiscount(
            shop_key=0, reseller_id=None, active_slot=0, title="all", scope="all", mode="permanent",
            reduction_kind="percent", reduction_value=20, request_key=secrets.token_hex(16),
        )])
        await self.session.commit()
        quote = (await self.quote()).json()
        self.assertEqual(quote["price"], 20_000)
        response = await self.checkout(price=20_000)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["checkout"]["amount"], 20_000)

    async def test_sizes_outside_the_shop_range_are_refused(self) -> None:
        self.assertEqual((await self.quote(gb=101)).status_code, 400)
        self.assertEqual((await self.quote(days=61)).status_code, 400)
        self.assertEqual((await self.quote(gb=0)).status_code, 422)
        for bad in ({"gb": 101}, {"days": 0}, {"gb": True}, {"gb": 1.5}, {"days": "30"}, {"gb": -1}):
            response = await self.checkout(**bad)
            self.assertEqual(response.status_code, 400, (bad, response.text))
        self.assertEqual(await self.order_count(), 0)

    async def test_switched_off_or_unlinked_custom_plan_is_neither_offered_nor_sold(self) -> None:
        for change in ({"custom_plan_enabled": "0"}, {"custom_plan_group_ids": ""}):
            with self.subTest(change=change):
                self.settings.update(change)
                payload = await catalog_plans_payload(self.session)
                self.assertEqual(payload["custom_plans"], [])
                self.assertEqual((await self.quote()).status_code, 400)
                self.assertEqual((await self.checkout()).status_code, 400)
                self.settings.update({"custom_plan_enabled": "1", "custom_plan_group_ids": "5"})
        self.assertEqual(await self.order_count(), 0)

    async def test_offered_with_its_ranges_next_to_the_catalog(self) -> None:
        payload = await catalog_plans_payload(self.session)
        self.assertEqual(payload["custom_plans"], [{
            "category_id": None, "name": "پلن دلخواه",
            "min_gb": 1, "max_gb": 100, "min_days": 1, "max_days": 60,
        }])


class CustomPlanCheckoutTests(MiniAppCustomPlanTestCase):
    async def test_order_is_made_at_the_confirmed_price_and_paid_once(self) -> None:
        response = await self.checkout()
        self.assertEqual(response.status_code, 200, response.text)
        checkout = response.json()["checkout"]
        self.assertEqual((checkout["amount"], checkout["gb"], checkout["days"]), (PRICE_10GB_30D, 10, 30))
        self.assertEqual(await self.wallet(), 100_000, "nothing is paid before the customer confirms")
        order = await self.session.get(Order, checkout["order_id"])
        plan = await self.session.get(Plan, order.plan_id)
        self.assertEqual((order.note, plan.data_limit_gb, plan.duration_days, plan.is_active), ("custom", 10, 30, False))
        self.assertEqual(plan.pg_group_ids, "5")
        results = await asyncio.gather(*(
            self.client.post(f"/api/mini/checkout/{checkout['order_id']}/pay") for _ in range(3)
        ))
        self.assertTrue(any(r.status_code == 200 for r in results), [r.text for r in results])
        self.assertEqual(await self.wallet(), 100_000 - PRICE_10GB_30D)
        debits = await self.session.scalar(
            select(func.count()).select_from(WalletTransaction).where(WalletTransaction.user_id == 1)
        )
        self.assertEqual(debits, 1, "repeated and concurrent pays debit once")

    async def test_a_changed_price_is_refused_before_any_order(self) -> None:
        response = await self.checkout(price=PRICE_10GB_30D - 1)
        self.assertEqual(response.status_code, 400)
        self.assertIn("قیمت", response.json()["detail"])
        self.assertEqual(await self.order_count(), 0)

    async def test_discount_code_is_reserved_on_the_custom_order(self) -> None:
        response = await self.checkout(code="OFF20")
        self.assertEqual(response.status_code, 200, response.text)
        checkout = response.json()["checkout"]
        self.assertEqual((checkout["amount"], checkout["discount"]), (20_000, 5_000))

    async def test_codes_switched_off_refuse_a_code(self) -> None:
        self.settings["pay_discount_enabled"] = "0"
        self.assertEqual((await self.checkout(code="OFF20")).status_code, 403)
        self.assertEqual(await self.order_count(), 0)

    async def test_rejected_code_cancels_the_order_and_drops_its_hidden_plan(self) -> None:
        self.assertEqual((await self.checkout(code="NOPE")).status_code, 400)
        orders = list(await self.session.scalars(select(Order)))
        self.assertEqual([o.status for o in orders], ["cancelled"])
        self.assertEqual(await self.session.scalar(select(func.count()).select_from(Plan)), 2)

    async def test_cancel_discards_the_hidden_plan(self) -> None:
        order_id = (await self.checkout()).json()["checkout"]["order_id"]
        cancel = await self.client.post(f"/api/mini/checkout/{order_id}/cancel")
        self.assertEqual(cancel.status_code, 200, cancel.text)
        self.session.expire_all()
        self.assertEqual((await self.session.get(Order, order_id)).status, "cancelled")
        self.assertEqual(await self.session.scalar(select(func.count()).select_from(Plan)), 2)

    async def test_open_unpaid_custom_orders_are_limited(self) -> None:
        for _ in range(OPEN_CUSTOM_CHECKOUT_LIMIT):
            self.assertEqual((await self.checkout()).status_code, 200)
        self.assertEqual((await self.checkout()).status_code, 400)
        self.assertEqual(await self.order_count(), OPEN_CUSTOM_CHECKOUT_LIMIT)

    async def test_another_customer_cannot_pay_cancel_or_take_the_order(self) -> None:
        order_id = (await self.checkout()).json()["checkout"]["order_id"]
        self.caller_id = 2
        self.assertEqual((await self.client.post(f"/api/mini/checkout/{order_id}/pay")).status_code, 400)
        self.assertEqual((await self.client.post(f"/api/mini/checkout/{order_id}/cancel")).status_code, 400)
        self.assertNotEqual(
            (await self.client.post(f"/api/mini/custom-plan/{order_id}/free", json={})).status_code, 200
        )
        self.assertEqual((await self.wallet(1), await self.wallet(2)), (100_000, 100_000))
        self.session.expire_all()
        self.assertEqual((await self.session.get(Order, order_id)).status, "pending")

    async def test_free_checkout_needs_the_staff_right(self) -> None:
        order_id = (await self.checkout()).json()["checkout"]["order_id"]
        response = await self.client.post(f"/api/mini/custom-plan/{order_id}/free", json={})
        self.assertEqual(response.status_code, 403)
        self.session.expire_all()
        self.assertEqual((await self.session.get(Order, order_id)).status, "pending")


class CustomPlanCategoryAndShopTests(MiniAppCustomPlanTestCase):
    async def add_category(self, category_id: int, *, owner: int | None, **sales) -> None:
        await add_rows(self.session, [
            PlanCategory(id=category_id, name=f"<b>cat{category_id}</b>", audience="users", owner_reseller_id=owner),
            PlanCategorySales(category_id=category_id, custom_enabled=True, **sales),
        ])
        await self.session.commit()

    async def test_category_custom_plan_uses_its_own_terms_and_joins_the_category(self) -> None:
        await self.add_category(9, owner=None, custom_price_per_gb=2000, custom_max_gb=20)
        offers = (await catalog_plans_payload(self.session))["custom_plans"]
        self.assertEqual([o["category_id"] for o in offers], [None, 9])
        self.assertEqual((offers[1]["name"], offers[1]["max_gb"]), ("پلن دلخواه — <b>cat9</b>", 20))
        quote = (await self.quote(category_id=9)).json()
        self.assertEqual(quote["price"], 10 * 2000 + 30 * 500)
        response = await self.checkout(category_id=9, price=quote["price"])
        self.assertEqual(response.status_code, 200, response.text)
        order = await self.session.get(Order, response.json()["checkout"]["order_id"])
        self.assertEqual((await self.session.get(Plan, order.plan_id)).category_id, 9)
        self.assertEqual((await self.quote(category_id=9, gb=21)).status_code, 400)

    async def test_category_of_another_shop_is_refused(self) -> None:
        await self.add_category(9, owner=SHOP)
        self.assertEqual([o["category_id"] for o in (await catalog_plans_payload(self.session))["custom_plans"]], [None])
        self.assertEqual((await self.quote(category_id=9)).status_code, 400)
        self.assertEqual((await self.checkout(category_id=9)).status_code, 400)
        self.assertEqual(await self.order_count(), 0)

    async def test_shop_never_inherits_the_platform_link(self) -> None:
        # The merged shop settings show the platform's group; the shop has saved none of its own.
        self.assertEqual(await custom_plan_offers(self.session, dict(self.settings), shop_id=SHOP), [])
        await add_rows(self.session, [ResellerSetting(reseller_user_id=SHOP, key="custom_plan_group_ids", value="7")])
        await self.session.commit()
        offers = await custom_plan_offers(self.session, dict(self.settings), shop_id=SHOP)
        self.assertEqual([o["category_id"] for o in offers], [None])

    async def test_custom_plans_are_offered_without_any_fixed_plan(self) -> None:
        await self.session.execute(Plan.__table__.update().values(is_active=False))
        await self.session.commit()
        await self.add_category(9, owner=None)
        offers = await custom_plan_offers(self.session, dict(self.settings), shop_id=None)
        self.assertEqual([o["category_id"] for o in offers], [None, 9])
        self.assertEqual([o["category_id"] for o in (await catalog_plans_payload(self.session))["custom_plans"]], [None, 9])
        self.assertEqual((await self.checkout()).status_code, 200)


if __name__ == "__main__":
    unittest.main()
