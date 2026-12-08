"""Deleting a gift or discount code from the web panel, scoped to the staff member's shop."""

from __future__ import annotations

import unittest

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.ux20_pages import register_ux20_pages
from app.db.models import Base, BotUser, ChargeCode, ChargeCodeUse, Order, Plan, ShopStaffAction
from app.services.charge_codes import create_charge_code, redeem_charge_code
from app.services.gift_codes import consume_gift_discount
from app.services.orders import _release_order_discount, apply_discount_to_order, cancel_order
from tests.postgres_support import scoped_async_engine

OWNER = {"role": "admin", "id": 1, "org_principal_id": 1, "org_depth": 0, "org_parent_id": None,
         "org_status": "active"}
SHOP_ID = 3
OTHER_SHOP_ID = 4


def shop_staff(shop_id: int) -> dict:
    return {"role": "reseller", "bot_user_id": shop_id, "permissions": ["gift_codes"]}


class GiftCodeDeleteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=1, referral_code="one"),
                BotUser(id=2, telegram_id=2, referral_code="two"),
                BotUser(id=SHOP_ID, telegram_id=3, referral_code="shop"),
                BotUser(id=OTHER_SHOP_ID, telegram_id=4, referral_code="other"),
                Plan(id=1, name="paid", price=200_000, duration_days=30),
            ])
            await session.commit()
        self.staff: dict = dict(OWNER)

        async def get_db():
            async with self.Session() as session:
                yield session

        app = FastAPI()
        register_ux20_pages(app, render=lambda *a, **k: None, require_staff=lambda: self.staff,
                            require_admin=lambda: self.staff, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()

    async def discount_code(self, *, shop_id: int | None = None) -> ChargeCode:
        async with self.Session() as session:
            return await create_charge_code(
                session, kind="discount", percent=20, max_uses=None, reseller_id=shop_id
            )

    async def order(self, session, *, user_id: int = 1, shop_id: int | None = None) -> Order:
        row = Order(user_id=user_id, amount=200_000, reseller_id=shop_id, status="pending", plan_id=1)
        session.add(row)
        await session.commit()
        return row

    async def delete(self, code_id: int) -> str:
        response = await self.client.post(f"/plans/gift-codes/{code_id}/delete")
        self.assertEqual(response.status_code, 303)
        return response.headers["location"]

    async def code_exists(self, code_id: int) -> bool:
        async with self.Session() as session:
            return await session.get(ChargeCode, code_id) is not None

    async def test_used_code_is_deleted_with_its_history_and_audited(self) -> None:
        code = await self.discount_code()
        async with self.Session() as session:
            order = await apply_discount_to_order(session, await self.order(session), code.code)
            order.status = "delivered"
            await consume_gift_discount(session, order)
            await session.commit()

        self.assertIn("ok=", await self.delete(code.id))

        self.assertFalse(await self.code_exists(code.id))
        async with self.Session() as session:
            uses = await session.scalar(select(func.count(ChargeCodeUse.id)))
            audit = await session.scalar(
                select(ShopStaffAction.action).where(ShopStaffAction.target_id == code.id)
            )
            paid = await session.get(Order, order.id)
            with self.assertRaisesRegex(ValueError, "نامعتبر"):
                await apply_discount_to_order(session, await self.order(session), code.code)
        self.assertEqual(uses, 0)
        self.assertEqual(audit, "gift_code_delete")
        self.assertEqual((paid.discount_code, paid.discount_amount), (code.code, 40_000))

    async def test_redeemed_wallet_code_can_be_deleted(self) -> None:
        async with self.Session() as session:
            code = await create_charge_code(session, amount=50_000, max_uses=5)
            await redeem_charge_code(session, user=await session.get(BotUser, 1), code=code.code)
            await session.commit()

        self.assertIn("ok=", await self.delete(code.id))
        self.assertFalse(await self.code_exists(code.id))

    async def test_code_reserved_by_unpaid_order_is_kept_until_released(self) -> None:
        code = await self.discount_code()
        async with self.Session() as session:
            order = await apply_discount_to_order(session, await self.order(session), code.code)

        self.assertIn("err=", await self.delete(code.id))
        self.assertTrue(await self.code_exists(code.id))

        async with self.Session() as session:
            order = await session.get(Order, order.id)
            await cancel_order(session, order)
            await _release_order_discount(session, order)
            await session.commit()
        self.assertIn("ok=", await self.delete(code.id))
        self.assertFalse(await self.code_exists(code.id))

    async def test_repeated_delete_reports_missing_code(self) -> None:
        code = await self.discount_code()
        self.assertIn("ok=", await self.delete(code.id))
        self.assertIn("err=", await self.delete(code.id))

    async def test_shop_cannot_delete_another_shops_or_platform_code(self) -> None:
        own = await self.discount_code(shop_id=SHOP_ID)
        other = await self.discount_code(shop_id=OTHER_SHOP_ID)
        platform = await self.discount_code()
        self.staff = shop_staff(SHOP_ID)

        self.assertIn("err=", await self.delete(other.id))
        self.assertIn("err=", await self.delete(platform.id))
        self.assertTrue(await self.code_exists(other.id))
        self.assertTrue(await self.code_exists(platform.id))
        self.assertIn("ok=", await self.delete(own.id))
        self.assertFalse(await self.code_exists(own.id))

    async def test_owner_cannot_delete_a_shops_code(self) -> None:
        code = await self.discount_code(shop_id=SHOP_ID)
        self.assertIn("err=", await self.delete(code.id))
        self.assertTrue(await self.code_exists(code.id))

    async def test_staff_without_permission_cannot_delete(self) -> None:
        code = await self.discount_code(shop_id=SHOP_ID)
        self.staff = {"role": "reseller", "bot_user_id": SHOP_ID, "permissions": []}
        self.assertEqual(await self.delete(code.id), "/home")
        self.assertTrue(await self.code_exists(code.id))


if __name__ == "__main__":
    unittest.main()
