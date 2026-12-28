"""The customer's chat: a discount code on a plan reservation, typed or tapped, then paid."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.db.models import (
    BotUser,
    ChargeCode,
    LoyaltyDiscountEntitlement,
    Plan,
    PlanCategory,
    ServiceReservation,
    Setting,
    UserService,
)
from app.services import discount_checkout
from app.services.gift_codes import create_gift_code
from app.services.users import clear_settings_cache
from tests.chat_sim import ChatSim
from tests.test_service_reservations import FakePG

CUSTOMER_TG = 5100
SERVICE, PLAN = 1, 11
PRICE = 1000
OPEN_PLAN, PAY = f"svc:rsvq:{SERVICE}:{PLAN}", f"svc:rsvok:{SERVICE}:{PLAN}"


class ReservationDiscountBotTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        discount_checkout._failures.clear()
        panel = FakePG()
        for target, value in (
            ("app.services.service_reservations.get_pg", lambda: panel),
            ("app.services.pasarguard.get_pg", lambda: panel),
            ("app.services.service_reservations.get_pg_for_reseller", AsyncMock(return_value=panel)),
        ):
            started = patch(target, value)
            started.start()
            self.addCleanup(started.stop)
        self.sim = ChatSim(CUSTOMER_TG, name="Customer")
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            session.add_all([
                BotUser(id=21, telegram_id=CUSTOMER_TG, referral_code="c21", wallet_balance=5000),
                PlanCategory(id=1, name="حجمی", audience="users"),
                Setting(key="service_reservation_enabled", value="1"),
            ])
            await session.flush()
            session.add(Plan(id=PLAN, name="ماهانه", price=PRICE, duration_days=30, data_limit_gb=10, pg_group_ids="1", category_id=1))
            await session.flush()
            session.add(UserService(id=SERVICE, bot_user_id=21, plan_id=PLAN, pg_user_id=101, pg_username="rsv"))
            await session.commit()
            await create_gift_code(session, code="SAVE20", kind="discount", percent=20, max_uses=None)
        clear_settings_cache()
        await self.sim.type("/start")

    def last(self):
        return [m for m in self.sim.telegram.visible() if m.from_bot][-1]

    def data(self) -> list[str]:
        return [data for row in self.last().inline for _, data in row]

    async def tap(self, data: str) -> None:
        await self.sim._tap(self.last(), data)

    async def reservations(self) -> list[ServiceReservation]:
        async with self.sim.Session() as session:
            return list(await session.scalars(select(ServiceReservation)))

    async def test_a_typed_code_changes_the_price_and_is_paid_with_it(self) -> None:
        await self.tap(OPEN_PLAN)
        self.assertIn(f"{PAY}:{PRICE}", self.data())
        await self.tap(f"svc:rsvd:{SERVICE}:{PLAN}")
        await self.sim.type("WRONG")
        self.assertIn("کد دیگری بفرستید", self.last().text)
        await self.sim.type("save20")
        self.assertIn("SAVE20", self.last().text)
        self.assertIn(f"{PAY}:800", self.data())
        await self.tap(f"{PAY}:800")
        (row,) = await self.reservations()
        self.assertEqual((row.amount, row.discount_amount, row.discount_code), (800, 200, "SAVE20"))
        async with self.sim.Session() as session:
            self.assertEqual((await session.get(BotUser, 21)).wallet_balance, 4200)

    async def test_removing_the_code_returns_to_the_full_price(self) -> None:
        await self.tap(OPEN_PLAN)
        await self.tap(f"svc:rsvd:{SERVICE}:{PLAN}")
        await self.sim.type("SAVE20")
        await self.tap(OPEN_PLAN)
        await self.tap(f"{PAY}:{PRICE}")
        (row,) = await self.reservations()
        self.assertEqual((row.amount, row.discount_code), (PRICE, None))
        async with self.sim.Session() as session:
            self.assertEqual(await session.scalar(select(ChargeCode.used_count)), 0)

    async def test_a_club_coupon_is_one_tap_and_a_strangers_is_refused(self) -> None:
        async with self.sim.Session() as session:
            session.add(BotUser(id=22, telegram_id=1, referral_code="c22"))
            await session.flush()
            session.add_all([
                LoyaltyDiscountEntitlement(id=5, user_id=21, code="LOYMINE", percent=50, status="available"),
                LoyaltyDiscountEntitlement(id=6, user_id=22, code="LOYOTHER", percent=90, status="available"),
            ])
            await session.commit()
        await self.tap(OPEN_PLAN)
        await self.tap(f"svc:rsvd:{SERVICE}:{PLAN}")
        coupons = [data for data in self.data() if data.startswith("svc:rsvl:")]
        self.assertEqual(coupons, [f"svc:rsvl:{SERVICE}:{PLAN}:5"])
        await self.tap(f"svc:rsvl:{SERVICE}:{PLAN}:6")
        self.assertNotIn("LOYOTHER", self.last().text)
        await self.tap(f"svc:rsvl:{SERVICE}:{PLAN}:5")
        self.assertIn(f"{PAY}:500", self.data())

    async def test_cancel_returns_to_the_plan(self) -> None:
        await self.tap(OPEN_PLAN)
        await self.tap(f"svc:rsvd:{SERVICE}:{PLAN}")
        await self.sim.tap("انصراف")
        self.assertIn(f"{PAY}:{PRICE}", self.data())

    async def test_a_shop_without_codes_shows_no_button(self) -> None:
        async with self.sim.Session() as session:
            session.add(Setting(key="pay_discount_enabled", value="0"))
            await session.commit()
        clear_settings_cache()
        await self.tap(OPEN_PLAN)
        self.assertNotIn(f"svc:rsvd:{SERVICE}:{PLAN}", self.data())


if __name__ == "__main__":
    unittest.main()
