"""A customer's ticket: shown with its text escaped, and «لغو» at any step of a new ticket creates nothing."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from aiogram.methods import EditMessageText, SendMessage
from sqlalchemy import func, select

from app.db.models import BotUser, Ticket, TicketMessage
from tests.chat_sim import ChatSim, Shown
from tests.postgres_support import add_rows

CUSTOMER_TG = 6501
HOSTILE = '<a href="tg://x">click</a> & <b>bold'


class CustomerChatCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(CUSTOMER_TG, name="Customer")
        await self.sim.start(owner=False)
        self.addAsyncCleanup(self.sim.stop)
        await self.sim.type("/start")


class TicketViewEscapingTests(CustomerChatCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        async with self.sim.Session() as session:
            customer_id = await session.scalar(select(BotUser.id).where(BotUser.telegram_id == CUSTOMER_TG))
            await add_rows(session, [Ticket(id=40, user_id=customer_id, subject=HOSTILE, status="open")])
            await add_rows(session, [TicketMessage(ticket_id=40, sender_id=CUSTOMER_TG, body=HOSTILE)])
            await session.commit()

    async def test_the_subject_and_messages_are_escaped(self) -> None:
        await self.sim._tap(Shown(997, True, "tickets"), "support:view:40")
        sent = [r.text for r in self.sim.telegram.requests if isinstance(r, (EditMessageText, SendMessage))]
        shown = "\n".join(str(text) for text in sent)
        self.assertIn("&lt;b&gt;bold", shown)
        self.assertGreaterEqual(shown.count("&lt;a href="), 2)
        self.assertNotIn("<b>bold", shown)
        self.assertNotIn('<a href="tg://x">', shown)

    async def test_cancel_at_the_reply_step_adds_no_message(self) -> None:
        await self.sim._tap(Shown(997, True, "tickets"), "support:view:40")
        await self.sim.type("لغو")
        await self.sim.type("a message after cancelling")
        async with self.sim.Session() as session:
            replies = await session.scalar(select(func.count()).select_from(TicketMessage))
        self.assertEqual(replies, 1)



class NewTicketCancelTests(CustomerChatCase):
    async def ticket_count(self) -> int:
        async with self.sim.Session() as session:
            return int(await session.scalar(select(func.count()).select_from(Ticket)))

    async def test_cancel_at_the_subject_or_the_body_creates_no_ticket(self) -> None:
        for steps in (["لغو"], ["Subject", "لغو"]):
            with self.subTest(steps=steps):
                await self.sim._tap(Shown(996, True, "support"), "support:new")
                for text in steps:
                    await self.sim.type(text)
                await self.sim.type("a message after cancelling")
                self.assertEqual(await self.ticket_count(), 0)


if __name__ == "__main__":
    unittest.main()
