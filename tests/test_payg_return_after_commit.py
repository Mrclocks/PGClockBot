"""A top-up that ends a pay-as-you-go suspension asks the panel only after the money is saved."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from sqlalchemy import update

from app.db.models import BotUser, ResellerProfile
from app.services import after_commit
from app.services.billing_suspend import finish_pending_suspensions
from app.services.wallet import credit_wallet
from tests.postgres_support import PostgresTestCase
from tests.test_shop_access_retry import FakePanel

RESELLER = 3
AMOUNT = 10_000_000
WARN_BELOW = 50_000


class PaygReturnTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.panel = FakePanel()
        self.panel.admin = "disabled"
        self.panel.users = {9: "disabled", 10: "disabled", 11: "disabled"}
        self.notice = AsyncMock()
        for target, value in (
            ("app.services.pasarguard.get_pg", lambda: self.panel),
            ("app.services.billing_suspend._notify_restored", self.notice),
            ("app.services.billing_suspend.get_low_balance_threshold", AsyncMock(return_value=WARN_BELOW)),
            ("app.db.session.SessionLocal", self.Session),
        ):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        async with self.Session() as session:
            session.add(BotUser(id=RESELLER, telegram_id=33, referral_code="s3", role="reseller", wallet_balance=0))
            await session.flush()
            session.add(ResellerProfile(
                id=1, user_id=RESELLER, billing_mode="payg", pg_admin_username="shop3", payg_wallet_linked=True,
                billing_suspended_at=datetime.now(timezone.utc), billing_suspended_user_ids="[9, 10]",
            ))
            await session.commit()

    async def background_work(self) -> None:
        await asyncio.gather(*after_commit._tasks)

    async def profile(self) -> ResellerProfile:
        async with self.Session() as session:
            return await session.get(ResellerProfile, 1)

    def panel_state(self) -> tuple[str, dict[int, str]]:
        return self.panel.admin, self.panel.users

    async def test_the_panel_is_asked_after_the_commit_and_everyone_returns(self) -> None:
        async with self.Session() as session:
            await credit_wallet(session, await session.get(BotUser, RESELLER), AMOUNT, "top-up", commit=False)
            await self.background_work()
            self.assertEqual(self.panel_state(), ("disabled", {9: "disabled", 10: "disabled", 11: "disabled"}))
            await session.commit()
        await self.background_work()
        self.assertEqual(self.panel_state(), ("active", {9: "active", 10: "active", 11: "disabled"}))
        profile = await self.profile()
        self.assertIsNone(profile.billing_suspended_at)
        self.assertFalse(profile.billing_access_pending)
        self.notice.assert_awaited_once()

    async def test_a_top_up_that_rolls_back_leaves_both_sides_suspended(self) -> None:
        async with self.Session() as session:
            await credit_wallet(session, await session.get(BotUser, RESELLER), AMOUNT, "top-up", commit=False)
            await session.rollback()
            # The same session saves something else later: the forgotten return must not start then.
            await session.execute(update(BotUser).where(BotUser.id == RESELLER).values(points_balance=1))
            await session.commit()
        await self.background_work()
        self.assertEqual(self.panel.admin, "disabled")
        self.assertIsNotNone((await self.profile()).billing_suspended_at)
        self.notice.assert_not_awaited()

    async def test_releasing_a_savepoint_does_not_start_it(self) -> None:
        async with self.Session() as session:
            user = await session.get(BotUser, RESELLER)
            async with session.begin_nested():
                await credit_wallet(session, user, AMOUNT, "top-up", commit=False)
            await self.background_work()
            self.assertEqual(self.panel.admin, "disabled")
            await session.commit()
        await self.background_work()
        self.assertEqual(self.panel.admin, "active")

    async def test_a_panel_that_is_down_is_asked_again_by_the_scheduler(self) -> None:
        self.panel.down = True
        async with self.Session() as session:
            await credit_wallet(session, await session.get(BotUser, RESELLER), AMOUNT, "top-up")
        await self.background_work()
        profile = await self.profile()
        self.assertIsNone(profile.billing_suspended_at)
        self.assertTrue(profile.billing_access_pending)
        self.panel.down = False
        async with self.Session() as session:
            await finish_pending_suspensions(session)
        self.assertEqual(self.panel_state(), ("active", {9: "active", 10: "active", 11: "disabled"}))
        self.assertFalse((await self.profile()).billing_access_pending)

    async def test_a_small_top_up_keeps_the_suspension(self) -> None:
        async with self.Session() as session:
            await credit_wallet(session, await session.get(BotUser, RESELLER), WARN_BELOW, "top-up")
        await self.background_work()
        self.assertEqual(self.panel.admin, "disabled")
        self.assertIsNotNone((await self.profile()).billing_suspended_at)
