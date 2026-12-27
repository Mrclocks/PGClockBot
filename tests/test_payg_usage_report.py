"""The usage report shows what was really taken, for one representative only, on every surface."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI, HTTPException

from app.api.payg_usage_pages import register_payg_usage_pages
from app.bot.handlers import payg_usage_bot as bot
from app.db.models import BotUser, ResellerBillingTransaction, ResellerProfile, Role
from app.services.billing import GB
from app.services.miniapp_resellers import reseller_usage
from app.services.miniapp_staff import StaffDenied
from app.services.pasarguard import PasarGuardError
from app.services.payg_usage_report import NOT_PAYG, UsageReport, mini_usage, usage_report
from tests.test_payg_rate_changes import OTHER, SHOP, UPFRONT, RateChangeCase

# 14:40 in Tehran, whose hours start at half past in UTC.
NOW = datetime(2026, 5, 10, 11, 10, tzinfo=timezone.utc)
OWNER = {"role": "admin", "username": "owner"}


def panel(users: list | None = None, used: int | None = None) -> SimpleNamespace:
    admin = None if used is None else {"lifetime_used_traffic": used}
    return SimpleNamespace(
        get_users=AsyncMock(return_value={"users": users or []}), get_admin_gate=AsyncMock(return_value=("ok", admin)),
    )


class ReportCase(RateChangeCase):
    count = 0

    async def spent(self, minutes: float, amount: int, gb: float = 0, *, shop: int = SHOP, kind: str = "usage", rate: int = 1000) -> None:
        async with self.Session() as session:
            self.count += 1
            session.add(ResellerBillingTransaction(
                reseller_user_id=shop, kind=kind, amount=-amount, bytes_delta=int(gb * GB), rate_per_gb=rate, balance_after=0,
                idempotency_key=f"r{self.count}", created_at=NOW - timedelta(minutes=minutes),
            ))
            await session.commit()

    async def report(self, pg: SimpleNamespace | None = None, shop: int = SHOP) -> UsageReport:
        async with self.Session() as session:
            return await usage_report(session, await session.get(ResellerProfile, shop), pg or panel(), now=NOW)


class FigureTests(ReportCase):
    async def test_hours_are_tehran_hours_and_days_are_tehran_days(self) -> None:
        await self.spent(5, 1000, 1)
        await self.spent(45, 2000, 2)
        await self.spent(24 * 60 + 5, 5000, 5)
        report = await self.report()
        self.assertEqual([(one.label, one.amount, one.traffic) for one in report.hours],
                         [("۱۴:۰۰", 1000, GB), ("۱۳:۰۰", 2000, 2 * GB)])
        self.assertEqual([report.totals[key].amount for key in (24, 7, 30)], [3000, 8000, 8000])
        self.assertEqual([day["value"] for day in report.charts[7]["days"]][-2:], [5000, 3000])
        self.assertEqual(report.charts[24]["previous_total"], 5000)

    async def test_a_row_the_wallet_paid_in_part_counts_only_what_it_paid(self) -> None:
        await self.spent(5, 500, 10)
        self.assertEqual((await self.report()).totals[24].traffic, GB // 2)

    async def test_another_shop_top_ups_and_refunds(self) -> None:
        await self.spent(5, 9000, 9, shop=OTHER)
        await self.spent(5, -70_000, kind="topup")
        await self.spent(5, 4000, 4, kind="charge")
        await self.spent(4, -1000, kind="charge_refund")
        report = await self.report()
        self.assertEqual((report.totals[24].amount, report.totals[24].traffic), (3000, 0))

    async def test_time_left_only_for_a_shop_that_pays_by_use(self) -> None:
        await self.spent(26 * 60, 1)
        await self.spent(60, 240_000)
        self.assertIsNotNone((await self.report()).time_left)
        await self.set(ResellerProfile, SHOP, plan_id=UPFRONT)
        self.assertIsNone((await self.report()).time_left)


class TopUserTests(ReportCase):
    async def test_they_are_this_admins_and_idle_ones_are_left_out(self) -> None:
        pg = panel([{"username": "a", "used_traffic": 5}, {"username": "b", "used_traffic": 0}])
        self.assertEqual([one.username for one in (await self.report(pg)).top_users], ["a"])
        self.assertEqual(pg.get_users.await_args.kwargs["admin"], f"admin{SHOP}")

    async def test_without_an_admin_nobody_elses_users_are_read(self) -> None:
        await self.set(ResellerProfile, SHOP, pg_admin_username=None)
        pg = panel([{"username": "a", "used_traffic": 5}])
        self.assertEqual((await self.report(pg)).top_users, [])
        pg.get_users.assert_not_awaited()

    async def test_a_panel_that_is_down_leaves_the_figures(self) -> None:
        await self.spent(5, 1000, 1)
        down = AsyncMock(side_effect=PasarGuardError("down", 502))
        pg = SimpleNamespace(get_users=down, get_admin_gate=down)
        report = await self.report(pg)
        self.assertIsNone(report.top_users)
        self.assertEqual(report.totals[24].amount, 1000)
        self.assertIsNone(mini_usage(report)["top_users"])
        self.assertIn("جواب نداد", bot.report_text(report))


class AccessTests(ReportCase):
    async def page(self, path: str, staff: dict, **kwargs: int) -> tuple[str, dict]:
        app, shown = FastAPI(), {}

        def render(_request, template: str, context: dict) -> str:
            shown.update(context, template=template)
            return template

        register_payg_usage_pages(app, render=render, require_admin=lambda: staff, require_staff=lambda: staff, get_db=lambda: None)
        route = next(one for one in app.routes if getattr(one, "path", "") == path)
        async with self.Session() as session:
            with patch("app.api.payg_usage_pages.get_pg", return_value=panel()):
                answer = await route.endpoint(request=SimpleNamespace(query_params={}), staff=staff, session=session, **kwargs)
        return (answer if isinstance(answer, str) else answer.headers["location"]), shown

    async def test_a_representative_reads_its_own_and_its_staff_nothing(self) -> None:
        await self.set(BotUser, SHOP, wallet_balance=77)
        answer, shown = await self.page("/my-subscription/usage", {"role": "reseller", "bot_user_id": SHOP})
        self.assertEqual((answer, shown["report"].balance), ("payg_usage.html", 77))
        with self.assertRaises(HTTPException):
            await self.page("/my-subscription/usage", {"role": "reseller", "reseller_id": SHOP})

    async def test_a_shop_with_a_fixed_package_has_no_report(self) -> None:
        await self.set(ResellerProfile, SHOP, billing_mode="fixed")
        for path, staff, more in (
            ("/my-subscription/usage", {"role": "reseller", "bot_user_id": SHOP}, {}),
            ("/finance/payg/{shop_id}", OWNER, {"shop_id": SHOP}), ("/finance/payg/{shop_id}", OWNER, {"shop_id": 10**12}),
        ):
            self.assertTrue((await self.page(path, staff, **more))[0].startswith("/"))

    async def test_the_mini_app_gives_it_to_the_platforms_admin_only(self) -> None:
        async with self.Session() as session:
            with patch("app.services.miniapp_resellers.get_pg", return_value=panel()):
                data = await reseller_usage(session, SimpleNamespace(is_admin=True), SHOP)
                self.assertEqual(data["balance"], 1_000_000)
                with self.assertRaises(StaffDenied):
                    await reseller_usage(session, SimpleNamespace(is_admin=False), SHOP)

    async def test_the_bot_card_opens_it_for_the_owner_only(self) -> None:
        with patch("app.bot.auth.is_bot_owner_principal", AsyncMock(return_value=True)), \
                patch("app.bot.auth.platform_can_manage_representatives", AsyncMock(return_value=True)), \
                patch.object(bot, "get_pg", return_value=panel([{"username": "<b>x", "used_traffic": 5}])), \
                patch.object(bot, "safe_edit_text", AsyncMock()) as shown:
            for role in (Role.USER.value, Role.ADMIN.value):
                callback = SimpleNamespace(data=f"adm:resellers:usage:{SHOP}", answer=AsyncMock(), message=object())
                async with self.Session() as session:
                    await bot.usage_of(callback, session=session, db_user=BotUser(id=1, telegram_id=1, role=role))
                self.assertEqual(shown.await_count, 0 if role == Role.USER.value else 1)
        self.assertNotIn("<b>x", shown.await_args.args[1])

    async def test_the_bot_refuses_a_shop_that_is_not_payg(self) -> None:
        callback = SimpleNamespace(answer=AsyncMock(), message=None)
        async with self.Session() as session:
            await bot._show(callback, session, ResellerProfile(billing_mode="fixed"), back="x")
        self.assertEqual(callback.answer.await_args.args[0], NOT_PAYG)


if __name__ == "__main__":
    unittest.main()
