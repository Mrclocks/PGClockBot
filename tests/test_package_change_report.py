"""The owner's report of package changes: only its period counts, names are escaped, and only the owner opens it."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.package_change_pages import PAGE, register_package_change_pages
from app.db.models import Base, BotUser, PackageChange, PgAdminSubscription
from app.services.finance_tabs import finance_tab_access
from app.services.package_change_report import ChangeReport, package_change_report
from tests.postgres_support import scoped_async_engine
from tests.test_billing_pages_design import OWNER, list_rows, page

NOW = datetime(2026, 5, 20, 12, tzinfo=timezone.utc)
HOSTILE = "<b>shop</b>"


class ReportCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        engine = scoped_async_engine()
        self.addAsyncCleanup(engine.dispose)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=5, telegram_id=55, referral_code="r5", role="reseller", full_name=HOSTILE),
                PgAdminSubscription(id=1, pg_username="rep", access_status="active", expires_at=NOW + timedelta(days=4)),
            ])
            await session.flush()
            rows = (
                ("upgrade", "done", 300, 1), ("upgrade", "done", 200, 3), ("downgrade", "done", 50, 2), ("other", "done", 0, 20),
                ("upgrade", "done", 999, 40), ("upgrade", "cancelled", 999, 1), ("downgrade", "scheduled", 70, 0),
            )
            session.add_all([
                PackageChange(
                    subscription_id=1, shop_id=5, pg_username="rep", from_name="A", to_name="B", direction=direction,
                    way="renewal", amount=amount, status=status, finished_at=NOW - timedelta(days=days) if days else None,
                )
                for direction, status, amount, days in rows
            ])
            await session.commit()

    async def report(self, period: str) -> ChangeReport:
        async with self.Session() as session:
            return await package_change_report(session, period, NOW)


class FigureTests(ReportCase):
    async def test_only_finished_changes_of_the_period_count(self) -> None:
        month, week = await self.report("month"), await self.report("week")
        self.assertEqual((month.upgrades, month.downgrades, month.total, month.paid), (2, 1, 4, 550))
        self.assertEqual((week.total, week.paid, [row.amount for row in week.done]), (3, 550, [300, 50, 200]))

    async def test_a_waiting_choice_is_listed_with_its_start(self) -> None:
        waiting = (await self.report("day")).waiting
        self.assertEqual([(row.amount, row.at, row.is_downgrade) for row in waiting], [(70, NOW + timedelta(days=4), True)])

    async def test_the_page_escapes_names_and_every_row_opens_its_shop(self) -> None:
        report = await self.report("month")
        shown = page("package_changes.html", PAGE, OWNER, report=report, finance_access=finance_tab_access(OWNER))
        self.assertNotIn(HOSTILE, shown)
        self.assertEqual(shown.count('class="li-only li-open" href="/resellers?edit=5"'), 5)
        self.assertEqual(len(list_rows(shown)), 5)
        for kind in ("ارتقا", "تنزل"):
            self.assertRegex(shown, f'<span class="badge (neutral|warn)">{kind}</span>', "a row hides a badge of the usual state")


class AccessTests(ReportCase):
    async def test_only_the_platform_owner_opens_it(self) -> None:
        async def get_db():
            async with self.Session() as session:
                yield session

        async def nobody() -> dict:
            raise HTTPException(403)

        async def owner() -> dict:
            return dict(OWNER)

        def render(_request: Request, template: str, _ctx: dict) -> HTMLResponse:
            return HTMLResponse(template)

        for guard, status in ((nobody, 403), (owner, 200)):
            app = FastAPI()
            register_package_change_pages(app, render=render, require_admin=guard, get_db=get_db)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
                self.assertEqual((await client.get(PAGE, params={"period": "x'--"})).status_code, status)


if __name__ == "__main__":
    unittest.main()
