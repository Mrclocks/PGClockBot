"""The emergency and reservation tabs show only for a shop that uses them, and one shop never decides for another."""

from __future__ import annotations

import unittest

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, ServiceEmergency, UserService
from app.services.finance_desks import EMERGENCY, visible_finance_tabs
from app.services.users import clear_settings_cache, set_setting
from tests.postgres_support import scoped_async_engine
from tests.test_finance_tabs import OWNER, shop_staff

SHOP = 5
DESK_STAFF = shop_staff(["orders", "emergency_service", "reservations"], bot_user_id=SHOP)


class FinanceDeskTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        clear_settings_cache()
        self.addCleanup(clear_settings_cache)
        engine = scoped_async_engine()
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.session = async_sessionmaker(engine, expire_on_commit=False)()
        self.addAsyncCleanup(self.session.close)
        self.session.add_all([BotUser(id=1, telegram_id=100, referral_code="u1"),
                              BotUser(id=SHOP, telegram_id=500, referral_code="shop", role="reseller")])
        await self.session.commit()

    async def tabs(self, staff: dict, **kwargs: str) -> tuple[bool, bool]:
        access = await visible_finance_tabs(self.session, staff, **kwargs)
        return access.emergency, access.reservations

    async def turn_on(self, key: str, shop_id: int) -> None:
        await set_setting(self.session, key, "1", reseller_id=shop_id)
        await self.session.commit()
        clear_settings_cache()

    async def test_a_desk_nobody_turned_on_is_hidden(self) -> None:
        self.assertEqual(await self.tabs(OWNER), (False, False))
        self.assertEqual(await self.tabs(DESK_STAFF), (False, False))

    async def test_the_open_desk_page_keeps_its_own_tab(self) -> None:
        self.assertEqual(await self.tabs(OWNER, current=EMERGENCY), (True, False))

    async def test_one_shops_switch_shows_the_desk_only_there(self) -> None:
        await self.turn_on("service_reservation_enabled", 0)
        self.assertEqual(await self.tabs(OWNER), (False, True))
        self.assertEqual(await self.tabs(DESK_STAFF), (False, False))

    async def test_a_desk_with_earlier_rows_stays_after_the_switch_is_off(self) -> None:
        self.session.add(UserService(id=7, bot_user_id=1, pg_username="u7", shop_id=SHOP))
        await self.session.flush()
        self.session.add(ServiceEmergency(service_id=7, user_id=1, shop_id=SHOP, status="pending", gb=1, hours=24))
        await self.session.commit()
        self.assertEqual(await self.tabs(DESK_STAFF), (True, False))
        self.assertEqual(await self.tabs(OWNER), (False, False))

    async def test_a_desk_without_permission_stays_hidden_when_it_is_on(self) -> None:
        await self.turn_on("service_reservation_enabled", SHOP)
        self.assertEqual(await self.tabs(shop_staff(["orders"], bot_user_id=SHOP)), (False, False))


if __name__ == "__main__":
    unittest.main()
