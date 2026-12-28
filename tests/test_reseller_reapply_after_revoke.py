"""A user whose shop was removed can apply for a shop again.

Revoking a shop closes that user's applications that were still waiting for review or
stuck in provisioning; left open they answered every new apply with «یک درخواست باز دارید».
An application still waiting for payment keeps its open order and is left to the order flows.
"""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import (
    BotUser,
    Order,
    OrderStatus,
    ResellerApplication,
    ResellerApplicationStatus,
    ResellerPlan,
    ResellerProfile,
    Role,
)
from app.services.pasarguard import PasarGuardError
from app.services.resellers import PanelAdminNotRemoved, create_application, revoke_reseller
from tests.closing_panel import empty_panel
from tests.postgres_support import scoped_async_engine

SHOP_TG = 970001
OTHER_TG = 970002


class ReapplyAfterRevokeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        from app.db import Base
        import app.db.models  # noqa: F401  (registers every table on Base.metadata)

        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            plan = ResellerPlan(name="shop", price=0)
            shop = BotUser(telegram_id=SHOP_TG, username="shop", full_name="shop",
                           role=Role.RESELLER.value, referral_code=f"RA{SHOP_TG}")
            other = BotUser(telegram_id=OTHER_TG, username="other", full_name="other",
                            role=Role.USER.value, referral_code=f"RA{OTHER_TG}")
            session.add_all([plan, shop, other])
            await session.flush()
            profile = ResellerProfile(user_id=int(shop.id), is_active=True)
            session.add(profile)
            await session.commit()
            self.plan_id, self.shop_id, self.other_id = int(plan.id), int(shop.id), int(other.id)
            self.profile_id = int(profile.id)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def _add_application(self, user_id: int, status: ResellerApplicationStatus, *, with_order: bool = False) -> int:
        async with self.Session() as session:
            app = ResellerApplication(user_id=user_id, plan_id=self.plan_id, status=status.value)
            session.add(app)
            await session.flush()
            if with_order:
                order = Order(user_id=user_id, amount=1000, status=OrderStatus.PENDING.value,
                              note=f"reseller_app:{int(app.id)}")
                session.add(order)
                await session.flush()
                app.order_id = int(order.id)
            await session.commit()
            return int(app.id)

    async def _revoke(self) -> None:
        with patch("app.services.reseller_bots.get_reseller_bot_manager", return_value=None):
            async with self.Session() as session:
                await revoke_reseller(session, self.shop_id, delete_pg_admin=True, reason="test")

    async def _status(self, app_id: int) -> str:
        async with self.Session() as session:
            return (await session.get(ResellerApplication, app_id)).status

    async def _apply(self, user_id: int) -> ResellerApplication:
        async with self.Session() as session:
            user = await session.get(BotUser, user_id)
            plan = await session.get(ResellerPlan, self.plan_id)
            app, _order = await create_application(session, user=user, plan=plan)
            return app

    async def test_application_left_awaiting_review_does_not_block_a_new_apply(self) -> None:
        stale = await self._add_application(self.shop_id, ResellerApplicationStatus.AWAITING_APPROVAL)
        await self._revoke()

        self.assertEqual(await self._status(stale), ResellerApplicationStatus.CANCELLED.value)
        fresh = await self._apply(self.shop_id)
        self.assertEqual(fresh.status, ResellerApplicationStatus.AWAITING_APPROVAL.value)

    async def test_application_stuck_in_provisioning_does_not_block_a_new_apply(self) -> None:
        stale = await self._add_application(self.shop_id, ResellerApplicationStatus.PROVISIONING)
        await self._revoke()

        self.assertEqual(await self._status(stale), ResellerApplicationStatus.CANCELLED.value)
        await self._apply(self.shop_id)

    async def test_application_waiting_for_payment_keeps_its_open_order(self) -> None:
        unpaid = await self._add_application(
            self.shop_id, ResellerApplicationStatus.PENDING_PAYMENT, with_order=True
        )
        await self._revoke()

        self.assertEqual(await self._status(unpaid), ResellerApplicationStatus.PENDING_PAYMENT.value)

    async def test_other_users_open_application_is_untouched(self) -> None:
        others = await self._add_application(self.other_id, ResellerApplicationStatus.AWAITING_APPROVAL)
        await self._revoke()

        self.assertEqual(await self._status(others), ResellerApplicationStatus.AWAITING_APPROVAL.value)

    async def test_failed_panel_delete_leaves_the_application_open(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, self.profile_id)).pg_admin_username = "pgshop"
            await session.commit()
        stale = await self._add_application(self.shop_id, ResellerApplicationStatus.AWAITING_APPROVAL)
        pg = empty_panel(AsyncMock(side_effect=PasarGuardError("no", 403)))
        with (
            patch("app.services.pasarguard.get_pg", return_value=pg),
            patch("app.services.resellers.assert_platform_may_delete_pg_admins", new=AsyncMock()),
        ):
            async with self.Session() as session:
                with self.assertRaises(PanelAdminNotRemoved):
                    await revoke_reseller(session, self.shop_id, delete_pg_admin=True, reason="test")

        self.assertEqual(await self._status(stale), ResellerApplicationStatus.AWAITING_APPROVAL.value)


if __name__ == "__main__":
    unittest.main()
