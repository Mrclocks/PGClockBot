"""The action center and the reseller capacity read in the bots, through the real dispatcher."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import reseller_capacity_sync_bot
from app.bot.inbox_entries import INBOX_CALLBACK, INBOX_ROOT
from app.bot.keyboards import CAPACITY_SYNC_PREFIX, admin_reseller_capacity_adjust_keyboard
from app.db.models import BotUser, PanelTicket, ResellerProfile, Ticket
from app.services.inbox_entries import inbox_entries
from app.services.panel_inbox import build_inbox_context
from tests.chat_sim import ChatSim

STAFF_TG = 7740
SHOP, OTHER, BUYER = 900, 901, 7


class BotCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        for patcher in (
            patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False)),
            patch("app.services.updates.check_github_update", AsyncMock(return_value={"update_available": False})),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sim = ChatSim(STAFF_TG)
        self.addAsyncCleanup(self.sim.stop)

    async def callback(self, data: str) -> None:
        await self.sim._tap(self.sim.telegram.visible()[-1], data)

    def last(self) -> str:
        return self.sim.telegram.visible()[-1].text


class ActionCenterTests(BotCase):
    async def seed(self) -> None:
        """Two waiting tickets of this shop's customers and one of another shop; an answer from the platform."""
        async with self.sim.Session() as session:
            session.add(BotUser(id=OTHER, telegram_id=9901, referral_code="o", role="reseller"))
            session.add(BotUser(id=BUYER, telegram_id=9007, referral_code="b", reseller_id=SHOP))
            await session.flush()
            session.add_all([
                Ticket(user_id=BUYER, subject=name, status="open", reseller_id=shop)
                for name, shop in (("a", SHOP), ("b", SHOP), ("c", OTHER))
            ])
            session.add(PanelTicket(subject="پاسخ", opener_role="reseller", opener_reseller_user_id=SHOP, answered_unread=True))
            await session.commit()
        await self.sim.type("/start")

    async def test_a_shop_sees_its_own_work_opens_it_and_hides_it(self) -> None:
        await self.sim.start_shop(staff=True)
        await self.seed()
        await self.callback(INBOX_CALLBACK)
        shown = self.sim.telegram.visible()[-1]
        self.assertIn("تیکت", shown.text)
        self.assertNotIn("3 ", shown.text)
        self.assertNotIn("۳ ", shown.text)
        targets = [data for row in shown.inline for _label, data in row]
        self.assertIn("oq:s:t:w:0", targets)
        self.assertIn(f"{INBOX_ROOT}:h:ac:tickets", targets)
        await self.callback(f"{INBOX_ROOT}:h:ac:tickets")
        self.assertNotIn("oq:s:t:w:0", [data for row in self.sim.telegram.visible()[-1].inline for _l, data in row])
        # The web builds its list from the same dismissals.
        staff = {"role": "reseller", "bot_user_id": SHOP, "permissions": ["dashboard"]}
        async with self.sim.Session() as session:
            keys = [entry.dismiss_key for entry in inbox_entries(await build_inbox_context(session, None, staff))]
        self.assertNotIn("ac:tickets", keys)

    async def test_an_unknown_row_is_not_hidden_and_the_permission_is_checked(self) -> None:
        await self.sim.start_shop(staff=True)
        await self.seed()
        await self.callback(f"{INBOX_ROOT}:h:nonsense")
        self.assertIn("مرکز اقدام", self.last())
        # Every active shop has the dashboard; a shop stripped of all its rights has nothing.
        await self.sim.grant_shop("")
        await self.sim.type("/start")
        await self.callback(INBOX_CALLBACK)
        self.assertNotIn("مرکز اقدام", self.last())

    async def test_the_owner_opens_it_from_the_reports(self) -> None:
        await self.sim.start()
        await self.sim.type("/start")
        await self.callback("nv:adm:reports")
        await self.sim.tap("مرکز اقدام")
        self.assertIn("یادآوری تمام شدن سرویس خاموش است", self.last())
        await self.sim.tap("یک روز پنهان")
        self.assertIn("کاری در انتظار شما نیست", self.last())


class CapacitySyncTests(BotCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.sync = AsyncMock(return_value=(50, 0))
        patcher = patch.object(reseller_capacity_sync_bot, "sync_reseller_capacity", self.sync)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_the_owner_reads_the_capacity_of_one_reseller(self) -> None:
        await self.sim.start()
        async with self.sim.Session() as session:
            session.add(BotUser(id=SHOP, telegram_id=9900, referral_code="s", role="reseller"))
            await session.flush()
            session.add(ResellerProfile(user_id=SHOP, is_active=True, pg_admin_username="rep"))
            await session.commit()
        await self.sim.type("/start")
        buttons = admin_reseller_capacity_adjust_keyboard(SHOP).inline_keyboard
        self.assertIn(f"{CAPACITY_SYNC_PREFIX}{SHOP}", [button.callback_data for row in buttons for button in row])
        await self.callback(f"{CAPACITY_SYNC_PREFIX}{SHOP}")
        self.assertEqual(self.sync.await_args.args[1].user_id, SHOP)

    async def test_a_shop_may_not(self) -> None:
        await self.sim.start_shop(staff=True)
        await self.sim.type("/start")
        await self.callback(f"{CAPACITY_SYNC_PREFIX}{SHOP}")
        self.sync.assert_not_awaited()


del BotCase  # only its subclasses hold tests
if __name__ == "__main__":
    unittest.main()
