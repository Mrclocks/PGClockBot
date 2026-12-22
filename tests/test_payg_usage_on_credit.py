"""PAYG usage on a credit line: billed down to the line when the owner turns it on, reported when off."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import Base, BotUser, ResellerBillingTransaction, ResellerPlan, ResellerProfile
from app.services import billing_alerts, billing_suspend
from app.services.billing import (
    GB,
    SETTING_USAGE_ON_CREDIT,
    ensure_billing_enabled,
    run_billing_tick,
    tick_reseller_usage,
)
from app.services.billing_alerts import TickIssue
from app.services.formatting import format_toman
from app.services.shop_credit import CreditLimitChange, CreditStatus, set_credit_limit, set_credit_status
from app.services.users import set_setting
from tests.postgres_support import scoped_async_engine

RATE = 1_000
LINE = 50_000
SHOP, PLAIN_SHOP = 5, 6
OWNER_CHAT = 9001


class FakePanel:
    """A panel that reports traffic per admin and records who was switched off."""

    def __init__(self, used_gb: dict[str, int]) -> None:
        self.used_gb = used_gb
        self.disabled: list[str] = []

    async def get_admin_gate(self, username: str) -> tuple[str, dict]:
        return "ok", {"lifetime_used_traffic": self.used_gb[username] * GB}

    async def modify_admin(self, username: str, payload: dict) -> None:
        if payload.get("status") == "disabled":
            self.disabled.append(username)

    async def get_users(self, **_kw) -> dict:
        return {"users": []}


class UsageOnCreditCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.sent: list[tuple[list[int], str]] = []

        async def fake_send(_session, _shop, chat_ids, text, *, markup=None, rich=None) -> None:
            if "حساب نمی‌شود" in text:  # low-balance warnings have their own tests
                self.sent.append((list(chat_ids), text))

        for active in (
            patch.object(billing_alerts, "_send", fake_send),
            patch.object(billing_alerts, "get_settings", return_value=SimpleNamespace(admin_ids=[OWNER_CHAT])),
            patch.object(billing_suspend, "_notify_suspended", AsyncMock()),
        ):
            active.start()
            self.addCleanup(active.stop)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=SHOP, telegram_id=5, referral_code="a", role="reseller", wallet_balance=0),
                BotUser(id=PLAIN_SHOP, telegram_id=6, referral_code="b", role="reseller", wallet_balance=1_000_000),
                ResellerPlan(id=1, name="payg", billing_mode="payg", price_per_gb=RATE),
            ])
            session.add_all([
                ResellerProfile(id=1, user_id=SHOP, plan_id=1, billing_mode="payg", payg_wallet_linked=True,
                                pg_admin_username="credit"),
                ResellerProfile(id=2, user_id=PLAIN_SHOP, plan_id=1, billing_mode="payg", payg_wallet_linked=True,
                                pg_admin_username="plain"),
            ])
            await session.commit()
            await ensure_billing_enabled(session)
            await set_credit_limit(session, SHOP, CreditLimitChange(limit=LINE), actor="owner")

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()

    async def turn_on(self) -> None:
        async with self.Session() as session:
            await set_setting(session, SETTING_USAGE_ON_CREDIT, "1")
            await session.commit()

    async def tick(self, credit_gb: int, plain_gb: int = 0) -> FakePanel:
        panel = FakePanel({"credit": credit_gb, "plain": plain_gb})
        async with self.Session() as session:
            with patch("app.services.pasarguard.get_pg", return_value=panel):
                await run_billing_tick(session)
        return panel

    async def state(self, shop: int = SHOP) -> tuple[int, int, bool]:
        """Wallet, billed gigabytes, suspended."""
        async with self.Session() as session:
            user = await session.get(BotUser, shop)
            profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == shop))
            return (int(user.wallet_balance), int(profile.billing_watermark_bytes or 0) // GB,
                    profile.billing_suspended_at is not None)

    async def ledger(self, shop: int = SHOP) -> tuple[int, int]:
        async with self.Session() as session:
            row = (await session.execute(
                select(func.count(), func.coalesce(func.sum(ResellerBillingTransaction.amount), 0))
                .where(ResellerBillingTransaction.reseller_user_id == shop)
            )).one()
            return int(row[0]), int(row[1])


class SwitchedOffTests(UsageOnCreditCase):
    async def test_an_update_moves_no_money_and_suspends_nobody(self) -> None:
        panel = await self.tick(5_000)
        self.assertEqual(await self.state(), (0, 0, False))
        self.assertEqual(await self.ledger(), (0, 0))
        self.assertEqual(panel.disabled, [])

    async def test_the_owner_is_told_the_unbilled_amount_once(self) -> None:
        await self.tick(30)
        await self.tick(31)
        self.assertEqual([chats for chats, _ in self.sent], [[OWNER_CHAT]])
        text = self.sent[0][1]
        self.assertIn("ثبت مصرف از خط اعتبار", text)
        self.assertIn(format_toman(30_000), text)
        self.assertNotIn("قطع می‌شوند", text)

    async def test_the_notice_warns_when_turning_it_on_would_suspend(self) -> None:
        await self.tick(5_000)
        self.assertIn("قطع می‌شوند", self.sent[0][1])

    async def test_a_short_of_funds_notice_is_not_replaced(self) -> None:
        async with self.Session() as session:
            (await session.get(ResellerProfile, 1)).billing_tick_issue = TickIssue.WALLET_SHORT.value
            await session.commit()
        await self.tick(30)
        self.assertEqual(self.sent, [])


class SwitchedOnTests(UsageOnCreditCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.turn_on()

    async def test_usage_below_the_line_becomes_debt(self) -> None:
        await self.tick(20)
        self.assertEqual(await self.state(), (-20_000, 20, False))
        self.assertEqual(await self.ledger(), (1, -20_000))

    async def test_the_same_usage_is_billed_once(self) -> None:
        for _ in range(3):
            await self.tick(20)
        self.assertEqual(await self.ledger(), (1, -20_000))

    async def test_usage_past_the_line_stops_at_it_and_suspends(self) -> None:
        panel = await self.tick(5_000)
        self.assertEqual(await self.state(), (-LINE, 50, True))
        self.assertEqual(panel.disabled, ["credit"])

    async def test_wallet_is_used_before_credit(self) -> None:
        async with self.Session() as session:
            (await session.get(BotUser, SHOP)).wallet_balance = 15_000
            await session.commit()
        await self.tick(20)
        self.assertEqual(await self.state(), (-5_000, 20, False))

    async def test_a_shop_without_a_line_still_never_goes_negative(self) -> None:
        async with self.Session() as session:
            (await session.get(BotUser, PLAIN_SHOP)).wallet_balance = 0
            await session.commit()
        await self.tick(0, plain_gb=20)
        self.assertEqual(await self.state(PLAIN_SHOP), (0, 0, True))
        self.assertEqual(await self.ledger(PLAIN_SHOP), (0, 0))

    async def test_an_overdue_line_is_still_billed_and_a_blocked_one_suspends(self) -> None:
        async with self.Session() as session:
            await set_credit_status(session, SHOP, CreditStatus.OVERDUE, actor="ladder")
        await self.tick(10)
        self.assertEqual(await self.state(), (-10_000, 10, False))
        async with self.Session() as session:
            await set_credit_status(session, SHOP, CreditStatus.BLOCKED, actor="ladder")
        await self.tick(12)
        self.assertEqual(await self.state(), (-10_000, 10, True))

    async def test_the_shop_is_warned_as_its_line_fills(self) -> None:
        with patch("app.services.payg_gate.notify_credit_use", AsyncMock()) as notify:
            await self.tick(36)
            await self.tick(37)
        self.assertEqual([call.kwargs["level"] for call in notify.await_args_list], [70])

    async def test_racing_ticks_bill_once_and_stay_inside_the_line(self) -> None:
        async def one() -> None:
            async with self.Session() as session:
                profile = await session.get(ResellerProfile, 1)
                await tick_reseller_usage(session, profile, {"lifetime_used_traffic": 40 * GB})

        await asyncio.gather(*(one() for _ in range(6)))
        self.assertEqual(await self.state(), (-40_000, 40, False))
        self.assertEqual(await self.ledger(), (1, -40_000))


if __name__ == "__main__":
    unittest.main()
