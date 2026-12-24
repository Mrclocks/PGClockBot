"""«همهٔ … مورد» on the home page and the header bell lead to one list, so they show one number."""

from __future__ import annotations

import re
from unittest.mock import AsyncMock, patch

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser, Payment, Ticket
from app.services import panel_inbox
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

ALL_ITEMS = re.compile(r"همهٔ\s*([۰-۹]+)\s*مورد")
FRESH_COUNT = re.compile(r'data-inbox-count="(\d+)"')
FA = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")


class HomeWaitingCountTests(RoutesHarness):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        panel_inbox._SIDEBAR_CACHE.clear()
        self.addCleanup(panel_inbox._SIDEBAR_CACHE.clear)
        sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        patcher = patch("app.api.home_pages.SessionLocal", sessions)
        patcher.start()
        self.addCleanup(patcher.stop)
        async with sessions() as session:
            session.add(BotUser(id=1, telegram_id=101, referral_code="u1"))
            await session.flush()
            session.add(Payment(user_id=1, amount=1000, method="card", status="pending", receipt_file_id="AgAC1",
                                is_wallet_topup=True))
            session.add_all(Ticket(user_id=1, subject=f"t{n}", status="open") for n in range(3))
            await session.commit()

    async def test_the_home_page_counts_what_the_bell_counts(self) -> None:
        home = (await self.call(OWNER_SESSION, "GET", "/home/body")).text
        bell = (await self.call(OWNER_SESSION, "GET", "/inbox/panel")).text
        shown = [int(n.translate(FA)) for n in ALL_ITEMS.findall(home)]
        fresh = [int(n) for n in FRESH_COUNT.findall(bell)]
        self.assertEqual(len(fresh), 1)
        self.assertGreater(fresh[0], 1)
        self.assertEqual(shown, fresh)
        self.assertEqual([int(n) for n in FRESH_COUNT.findall(home)], fresh)

    async def test_a_cached_count_below_the_listed_items_is_read_again(self) -> None:
        read = AsyncMock(side_effect=[1, 4])
        with patch.object(panel_inbox, "sidebar_inbox_count", read):
            self.assertEqual(await panel_inbox.home_inbox_count(None, None, {}, shown=2), 4)
        read = AsyncMock(side_effect=[3])
        with patch.object(panel_inbox, "sidebar_inbox_count", read):
            self.assertEqual(await panel_inbox.home_inbox_count(None, None, {}, shown=2), 3)
