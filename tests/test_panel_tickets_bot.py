"""Shop-to-platform tickets and the demo user switch in the bots, through the real dispatcher."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import select

from app.bot.demo_user_entries import DEMO_ROOT
from app.bot.panel_ticket_entries import PANEL_TICKETS_CALLBACK, PANEL_TICKETS_ROOT
from app.db.models import BotUser, PanelTicket, PanelTicketMessage
from tests.chat_sim import ChatSim

STAFF_TG = 7720
SHOP, OTHER, BUYER, STRANGER = 900, 901, 7, 8
HOSTILE = "<b>Eve</b>"


class BotCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(STAFF_TG)
        self.addAsyncCleanup(self.sim.stop)

    async def open(self, *, shop: bool, permissions: str = "dashboard,tickets,users,demo_users") -> None:
        if shop:
            await self.sim.start_shop(staff=True)
            await self.sim.grant_shop(permissions)
        else:
            await self.sim.start()
        async with self.sim.Session() as session:
            if not shop:
                session.add(BotUser(id=SHOP, telegram_id=9900, referral_code="s", role="reseller"))
            session.add(BotUser(id=OTHER, telegram_id=9901, referral_code="o", role="reseller"))
            await session.flush()
            session.add_all([
                BotUser(id=BUYER, telegram_id=9007, referral_code="b", reseller_id=SHOP if shop else None),
                BotUser(id=STRANGER, telegram_id=9008, referral_code="c", reseller_id=OTHER),
                *(PanelTicket(id=number, subject=f"{HOSTILE} {number}", opener_role="reseller", owner_unread=True,
                              opener_reseller_user_id=owner, opener_label=HOSTILE)
                  for number, owner in ((1, SHOP), (2, OTHER))),
            ])
            await session.flush()
            session.add_all([
                PanelTicketMessage(ticket_id=number, sender_role="reseller", sender_label=HOSTILE, body=f"{HOSTILE} متن{number}")
                for number in (1, 2)
            ])
            await session.commit()
        await self.sim.type("/start")

    async def callback(self, data: str) -> None:
        shown = next(m for m in reversed(self.sim.telegram.visible()) if m.from_bot)
        await self.sim._tap(shown, data)

    def last(self) -> str:
        return self.sim.telegram.visible()[-1].text

    async def ticket(self, number: int) -> PanelTicket:
        async with self.sim.Session() as session:
            return await session.get(PanelTicket, number)

    async def bodies(self, number: int) -> list[str]:
        async with self.sim.Session() as session:
            rows = await session.scalars(
                select(PanelTicketMessage.body).where(PanelTicketMessage.ticket_id == number).order_by(PanelTicketMessage.id)
            )
            return list(rows)


class PanelTicketBotTests(BotCase):
    async def test_the_owner_answers_and_closes_a_shop_ticket(self) -> None:
        await self.open(shop=False)
        await self.callback("oq:p:t:w:0")
        await self.sim.tap("تیکت‌های نمایندگان")
        self.assertIn("#1", self.last())
        self.assertIn("#2", self.last())
        self.assertNotIn(HOSTILE, self.last())
        await self.sim.tap("#1 ")
        self.assertIn("متن1", self.last())
        self.assertNotIn(HOSTILE, self.last())
        self.assertFalse((await self.ticket(1)).owner_unread)
        await self.sim.tap("پاسخ")
        await self.sim.type("بررسی شد")
        await self.sim.tap("ثبت")
        self.assertEqual((await self.bodies(1))[1:], ["بررسی شد"])
        self.assertEqual((await self.ticket(1)).status, "answered")
        await self.callback(f"{PANEL_TICKETS_ROOT}:v:1")
        await self.sim.tap("بستن")
        self.assertEqual((await self.ticket(1)).status, "answered")
        await self.sim.tap("بله، ببند")
        self.assertEqual((await self.ticket(1)).status, "closed")
        await self.sim.tap("باز کردن دوباره")
        self.assertEqual((await self.ticket(1)).status, "open")

    async def test_a_shop_opens_a_ticket_with_a_priority(self) -> None:
        await self.open(shop=True)
        await self.callback("oq:s:t:w:0")
        await self.sim.tap("تیکت به مدیریت")
        await self.sim.tap("تیکت جدید")
        await self.sim.type("ab")
        await self.sim.type("قطعی نود")
        await self.sim.tap("فوری")
        await self.sim.type("از صبح قطع است")
        await self.sim.tap("ثبت")
        async with self.sim.Session() as session:
            ticket = await session.scalar(select(PanelTicket).where(PanelTicket.subject == "قطعی نود"))
        self.assertEqual((ticket.subject, ticket.priority, ticket.opener_reseller_user_id), ("قطعی نود", "urgent", SHOP))
        self.assertEqual(await self.bodies(ticket.id), ["از صبح قطع است"])

    async def test_a_shop_reaches_only_its_own_tickets(self) -> None:
        await self.open(shop=True)
        await self.callback(PANEL_TICKETS_CALLBACK)
        self.assertIn("#1", self.last())
        self.assertNotIn("#2", self.last())
        for data in ("v:2", "r:2", "c:2", "s:2:closed", "f:2:2"):
            await self.callback(f"{PANEL_TICKETS_ROOT}:{data}")
            self.assertNotIn("متن2", self.last(), data)
        self.assertEqual((await self.ticket(2)).status, "open")
        # A shop closes its ticket but does not set the platform's own states.
        await self.callback(f"{PANEL_TICKETS_ROOT}:s:1:in_progress")
        self.assertEqual((await self.ticket(1)).status, "open")

    async def test_without_the_ticket_permission_nothing_opens(self) -> None:
        await self.open(shop=True, permissions="dashboard,users")
        for data in (PANEL_TICKETS_CALLBACK, f"{PANEL_TICKETS_ROOT}:s:1:closed", "wz:pntnew:go"):
            await self.callback(data)
        self.assertEqual((await self.ticket(1)).status, "open")
        self.assertNotIn("#1", self.last())


class DemoUserBotTests(BotCase):
    async def is_demo(self, user_id: int) -> bool:
        async with self.sim.Session() as session:
            return bool((await session.get(BotUser, user_id)).is_demo)

    async def test_the_owner_marks_a_customer_and_takes_it_back(self) -> None:
        await self.open(shop=False)
        await self.callback(f"adm:users:view:{BUYER}")
        await self.sim.tap("کاربر دمو")
        await self.sim.tap("علامت‌گذاری")
        self.assertTrue(await self.is_demo(BUYER))
        await self.sim.tap("برگرداندن به مشتری عادی")
        self.assertFalse(await self.is_demo(BUYER))

    async def test_a_shop_marks_only_its_own_customers(self) -> None:
        await self.open(shop=True)
        await self.callback(f"{DEMO_ROOT}:s:{BUYER}:1")
        await self.callback(f"{DEMO_ROOT}:s:{BUYER}:1")
        await self.callback(f"{DEMO_ROOT}:s:{STRANGER}:1")
        self.assertTrue(await self.is_demo(BUYER))
        self.assertFalse(await self.is_demo(STRANGER))

    async def test_the_permission_is_checked_on_the_tap(self) -> None:
        await self.open(shop=True, permissions="dashboard,users,tickets")
        await self.callback(f"{DEMO_ROOT}:s:{BUYER}:1")
        self.assertFalse(await self.is_demo(BUYER))


del BotCase  # only its subclasses hold tests
if __name__ == "__main__":
    unittest.main()
