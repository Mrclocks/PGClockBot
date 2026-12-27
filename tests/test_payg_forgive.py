"""The owner forgives exactly the unpaid usage that was shown, once, and nobody else can."""

from __future__ import annotations

import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from sqlalchemy import select

from app.api import payg_usage_pages as pages
from app.bot.handlers import payg_usage_bot as bot
from app.db.models import BotUser, ResellerBillingTransaction, ResellerProfile, Role
from app.services import miniapp_resellers as mini
from app.services import payg_forgive as forgive
from app.services.billing import GB
from app.services.miniapp_staff import StaffDenied
from app.services.payg_usage_report import usage_report
from tests.test_payg_rate_changes import OTHER, SHOP, RateChangeCase
from tests.test_payg_usage_report import panel


class ForgiveCase(RateChangeCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.notice = AsyncMock()
        patcher = patch.object(forgive, "send_reseller_notice", self.notice)
        patcher.start()
        self.addCleanup(patcher.stop)
        # 10 GB are paid at 1000, then the wallet is empty: 5 GB at 1000 and 3 GB at 2000 stay unpaid.
        await self.tick(10)
        await self.set(BotUser, SHOP, wallet_balance=0)
        await self.tick(15)
        await self.rate(2000)
        await self.tick(15)
        await self.tick(18)

    async def forgive(self, start_gb: float = 10, end_gb: float = 18, used_gb: float | None = 18, shop: int = SHOP) -> forgive.Unbilled:
        async with self.Session() as session:
            return await forgive.forgive_usage(
                session, await session.get(ResellerProfile, shop), panel(used=None if used_gb is None else int(used_gb * GB)),
                start=int(start_gb * GB), end=int(end_gb * GB), actor="owner",
            )

    async def ledger(self, shop: int = SHOP) -> list[ResellerBillingTransaction]:
        async with self.Session() as session:
            return list(await session.scalars(
                select(ResellerBillingTransaction).where(ResellerBillingTransaction.reseller_user_id == shop)
                .order_by(ResellerBillingTransaction.id)
            ))


class ForgiveTests(ForgiveCase):
    async def test_a_top_up_pays_only_for_what_is_used_afterwards(self) -> None:
        self.assertEqual((await self.forgive()).cost, 11_000)
        await self.set(BotUser, SHOP, wallet_balance=50_000)
        await self.tick(20)
        self.assertEqual(await self.wallet(), 46_000)
        row = (await self.ledger())[1]
        self.assertEqual((row.kind, row.amount, row.bytes_delta, row.created_by), ("forgiven", 0, 8 * GB, "owner"))
        self.assertEqual(self.notice.await_count, 1)

    async def test_twice_at_once_forgives_once(self) -> None:
        results = await asyncio.gather(self.forgive(), self.forgive(), return_exceptions=True)
        self.assertEqual(sum(isinstance(one, ValueError) for one in results), 1)
        self.assertEqual([row.kind for row in await self.ledger()], ["usage", "forgiven"])

    async def test_only_what_was_shown_is_forgiven(self) -> None:
        self.assertEqual((await self.forgive(used_gb=30)).traffic, 8 * GB)
        await self.set(BotUser, SHOP, wallet_balance=50_000)
        await self.tick(30)
        self.assertEqual(await self.wallet(), 50_000 - 12 * 2000)

    async def test_usage_billed_or_used_differently_meanwhile_is_refused(self) -> None:
        for change in ({"start_gb": 9}, {"end_gb": 19}, {"start_gb": 18}, {"used_gb": None}, {"start_gb": 11}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                await self.forgive(**change)
        with self.assertRaises(ValueError):
            await self.forgive(shop=OTHER)
        self.assertEqual(len(await self.ledger()), 1)

    async def test_the_report_shows_it_and_does_not_count_a_forgiven_row(self) -> None:
        async with self.Session() as session:
            profile = await session.get(ResellerProfile, SHOP)
            before = await usage_report(session, profile, panel(used=18 * GB))
            self.assertEqual((before.unbilled.cost, before.totals[24].amount), (11_000, 10_000))
            self.assertIn("کسرنشده", bot.report_text(before))
        await self.forgive()
        async with self.Session() as session:
            after = await usage_report(session, await session.get(ResellerProfile, SHOP), panel(used=18 * GB))
        self.assertEqual((after.unbilled, after.totals[24].amount), (None, 10_000))


class AccessTests(ForgiveCase):
    async def test_the_web_page_needs_the_owner(self) -> None:
        app = FastAPI()
        pages.register_payg_usage_pages(app, render=None, require_admin=lambda: None, require_staff=lambda: None, get_db=lambda: None)
        route = next(one for one in app.routes if one.path == "/finance/payg/{shop_id}/forgive")
        for is_owner, rows in ((False, 1), (True, 2)):
            with patch.object(pages, "is_explicit_owner_staff", return_value=is_owner), \
                    patch.object(pages, "get_pg", return_value=panel(used=18 * GB)):
                async with self.Session() as session:
                    answer = await route.endpoint(shop_id=SHOP, start=10 * GB, end=18 * GB, staff={"role": "admin"}, session=session)
            self.assertIn("ok=" if is_owner else "err=", answer.headers["location"])
            self.assertEqual(len(await self.ledger()), rows)

    async def test_the_mini_app_needs_the_owner_not_only_the_admin_role(self) -> None:
        who = SimpleNamespace(is_admin=True, user=BotUser(id=1, telegram_id=1, role=Role.ADMIN.value))
        with patch.object(mini, "resolve_bot_org_principal", AsyncMock(return_value=None)), \
                patch.object(mini, "get_pg", return_value=panel(used=18 * GB)):
            async with self.Session() as session:
                with self.assertRaises(StaffDenied):
                    await mini.forgive_reseller_usage(session, who, SHOP, start=10 * GB, end=18 * GB)
                with self.assertRaises(StaffDenied):
                    await mini.remove_reseller_cap(session, who, SHOP)
                with patch.object(mini, "is_owner_principal", return_value=True):
                    await mini.forgive_reseller_usage(session, who, SHOP, start=10 * GB, end=18 * GB)
        self.assertEqual(len(await self.ledger()), 2)

    async def test_the_bot_asks_first_and_then_forgives_what_it_asked_about(self) -> None:
        shown = AsyncMock()
        with patch("app.bot.auth.is_bot_owner_principal", AsyncMock(return_value=True)), \
                patch("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)), \
                patch.object(bot, "get_pg", return_value=panel(used=18 * GB)), patch.object(bot, "safe_edit_text", shown):
            for step, role, rows in (("a", Role.ADMIN, 1), ("y", Role.USER, 1), ("y", Role.ADMIN, 2), ("y", Role.ADMIN, 2)):
                data = f"prf:{step}:{SHOP}:{10 * GB}:{18 * GB}"
                self.assertLessEqual(len(data), 64)
                callback = SimpleNamespace(data=data, answer=AsyncMock(), message=object())
                async with self.Session() as session:
                    await bot.forgive_step(callback, session=session, db_user=BotUser(id=1, telegram_id=1, role=role.value))
                self.assertEqual(len(await self.ledger()), rows)


if __name__ == "__main__":
    unittest.main()
