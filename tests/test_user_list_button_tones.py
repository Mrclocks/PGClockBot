"""«مسدود» in a customer's menu is the soft red of a dangerous action; «رفع مسدودی» is neutral."""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

BLOCK_FORM = re.compile(r'action="/users/(\d+)/block".*?<button class="([^"]+)"', re.S)


class BlockButtonToneTests(RoutesHarness):
    async def test_block_is_red_and_unblock_is_neutral(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([
                BotUser(id=1, telegram_id=101, referral_code="u1"),
                BotUser(id=2, telegram_id=102, referral_code="u2", is_blocked=True),
            ])
            await session.commit()
        page = (await self.call(OWNER_SESSION, "GET", "/users")).text
        tones = {int(user): set(classes.split()) & {"btn-danger", "btn-ghost"} for user, classes in BLOCK_FORM.findall(page)}
        self.assertEqual((tones[1], tones[2]), ({"btn-danger"}, {"btn-ghost"}))
