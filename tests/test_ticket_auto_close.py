"""Answered tickets the customer left idle are closed once, per desk, and the customer hears once."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy import select, update

from app.db.models import BotUser, ResellerSetting, Setting, Ticket
from app.jobs import ticket_auto_close as job
from app.services.ticket_auto_close import ClosedTicket, auto_close_cutoffs, close_idle_tickets, closed_notice
from tests.postgres_support import PostgresTestCase, add_shop_users

NOW = datetime(2026, 12, 2, 12, tzinfo=timezone.utc)
SHOP = 7
OTHER_SHOP = 8


class AutoCloseCase(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, SHOP, OTHER_SHOP)
        async with self.Session() as session:
            session.add_all([
                BotUser(id=1, telegram_id=1001, referral_code="c1"),
                Setting(key="ticket_auto_close_days", value="3"),
                ResellerSetting(reseller_user_id=SHOP, key="ticket_auto_close_days", value="10"),
            ])
            await session.commit()

    async def add_ticket(self, ticket_id: int, *, status: str, idle_days: float, shop: int | None = None) -> None:
        async with self.Session() as session:
            session.add(Ticket(id=ticket_id, user_id=1, subject=f"t{ticket_id}", status=status, reseller_id=shop))
            await session.commit()
            await session.execute(update(Ticket).where(Ticket.id == ticket_id)
                                  .values(updated_at=NOW - timedelta(days=idle_days)))
            await session.commit()

    async def statuses(self) -> dict[int, str]:
        async with self.Session() as session:
            return {int(t.id): t.status for t in await session.scalars(select(Ticket))}

    async def run_once(self) -> list[ClosedTicket]:
        async with self.Session() as session:
            return await close_idle_tickets(session, await auto_close_cutoffs(session, now=NOW))


class AutoCloseServiceTests(AutoCloseCase):
    async def test_only_answered_tickets_idle_past_their_desks_days_close(self) -> None:
        await self.add_ticket(1, status="answered", idle_days=4)                 # platform, 3 days: closes
        await self.add_ticket(2, status="answered", idle_days=2)                 # platform, too recent
        await self.add_ticket(3, status="open", idle_days=30)                    # waits on staff, never
        await self.add_ticket(4, status="answered", idle_days=4, shop=SHOP)      # shop wants 10 days
        await self.add_ticket(5, status="answered", idle_days=11, shop=SHOP)     # shop, closes
        await self.add_ticket(6, status="answered", idle_days=90, shop=OTHER_SHOP)  # shop has it off
        closed = await self.run_once()
        self.assertEqual([c.ticket_id for c in closed], [1, 5])
        self.assertEqual(await self.statuses(),
                         {1: "closed", 2: "answered", 3: "open", 4: "answered", 5: "closed", 6: "answered"})
        self.assertEqual(await self.run_once(), [], "a second run closes nothing more")

    async def test_concurrent_runs_close_each_ticket_once(self) -> None:
        for ticket_id in range(10, 16):
            await self.add_ticket(ticket_id, status="answered", idle_days=5)
        results = await asyncio.gather(*(self.run_once() for _ in range(3)))
        closed_ids = sorted(c.ticket_id for batch in results for c in batch)
        self.assertEqual(closed_ids, list(range(10, 16)))

    async def test_broken_or_out_of_range_settings_close_nothing(self) -> None:
        async with self.Session() as session:
            await session.execute(update(Setting).where(Setting.key == "ticket_auto_close_days").values(value="abc"))
            await session.execute(update(ResellerSetting).values(value="999"))
            await session.commit()
            self.assertEqual(await auto_close_cutoffs(session, now=NOW), {})
        await self.add_ticket(1, status="answered", idle_days=100)
        self.assertEqual(await self.run_once(), [])

    def test_the_customer_notice_escapes_the_subject(self) -> None:
        text = closed_notice(ClosedTicket(9, 1, None, "<b>x</b>"))
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)
        self.assertIn("#9", text)


class AutoCloseJobTests(AutoCloseCase):
    async def test_job_closes_first_then_tells_each_customer_once_through_their_desks_bot(self) -> None:
        await self.add_ticket(1, status="answered", idle_days=4)
        await self.add_ticket(5, status="answered", idle_days=11, shop=SHOP)
        main_bot, shop_bot = MagicMock(), MagicMock()
        main_bot.send_message, shop_bot.send_message = AsyncMock(), AsyncMock()
        shop_bot.session.close = AsyncMock()
        with (
            patch.object(job, "SessionLocal", self.Session),
            patch.object(job, "SEND_PAUSE_SECONDS", 0),
            patch.object(job, "datetime", MagicMock(now=MagicMock(return_value=NOW))),
            patch.object(job, "retire_ticket_notices", AsyncMock(return_value=0)),
            patch.object(job, "open_notify_bot_for_user", AsyncMock(return_value=(shop_bot, True))),
        ):
            self.assertEqual(await job.run_ticket_auto_close(main_bot), 2)
            self.assertEqual(await job.run_ticket_auto_close(main_bot), 0)
        main_bot.send_message.assert_awaited_once()
        shop_bot.send_message.assert_awaited_once()
        self.assertIn("#5", shop_bot.send_message.await_args.args[1])

    async def test_a_failed_notice_keeps_the_ticket_closed_and_the_batch_going(self) -> None:
        await self.add_ticket(1, status="answered", idle_days=4)
        await self.add_ticket(2, status="answered", idle_days=5)
        main_bot = MagicMock()
        from aiogram.exceptions import TelegramForbiddenError

        main_bot.send_message = AsyncMock(side_effect=[TelegramForbiddenError(method=MagicMock(), message="blocked"), None])
        with (
            patch.object(job, "SessionLocal", self.Session),
            patch.object(job, "SEND_PAUSE_SECONDS", 0),
            patch.object(job, "datetime", MagicMock(now=MagicMock(return_value=NOW))),
            patch.object(job, "retire_ticket_notices", AsyncMock(return_value=0)),
        ):
            self.assertEqual(await job.run_ticket_auto_close(main_bot), 2)
        self.assertEqual(main_bot.send_message.await_count, 2)
        self.assertEqual(set((await self.statuses()).values()), {"closed"})
