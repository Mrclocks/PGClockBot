"""«مسدود کردن» on a customer's card is the red of a dangerous action; «رفع مسدودی» is neutral."""

from __future__ import annotations

import re

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db.models import BotUser
from tests.test_update_owner_only import OWNER_SESSION, RoutesHarness

BLOCK_BUTTON = re.compile(r'action="/users/\d+/block".*?<button type="submit" class="([^"]+)"', re.S)


class BlockButtonToneTests(RoutesHarness):
    async def test_block_is_red_and_unblock_is_neutral(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add_all([
                BotUser(id=1, telegram_id=101, referral_code="u1"),
                BotUser(id=2, telegram_id=102, referral_code="u2", is_blocked=True),
            ])
            await session.commit()
        is_red = [
            "card-row--danger" in BLOCK_BUTTON.search((await self.call(OWNER_SESSION, "GET", f"/users/{uid}/card")).text)[1]
            for uid in (1, 2)
        ]
        self.assertEqual(is_red, [True, False])

    async def test_block_and_hold_answer_on_the_list_the_card_was_opened_over(self) -> None:
        async with async_sessionmaker(self.engine)() as session:
            session.add(BotUser(id=1, telegram_id=101, referral_code="u1"))
            await session.commit()
        opener = "/finance?tab=orders&page=2"
        for path, fields in (("/users/1/account-hold", {"action": "disable"}), ("/users/1/block", {})):
            for sent, expected in ((opener, opener), ("https://evil.example/", "/")):
                response = await self.call(OWNER_SESSION, "POST", path, data={**fields, "reason": "", "return_to": sent})
                self.assertEqual(response.status_code, 303, path)
                self.assertTrue(response.headers["location"].startswith(expected), response.headers["location"])
                self.assertNotIn("evil", response.headers["location"])
