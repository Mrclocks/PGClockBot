"""The owner deletes a customer from the bot: a typed reason first, the customer told, then the row removed."""

from __future__ import annotations

import unittest
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import ReplyKeyboardMarkup

from app.db.models import BotUser
from tests.chat_sim import ChatSim, Shown
from tests.postgres_support import add_rows

OWNER_TELEGRAM_ID = 6201
CUSTOMER_ID = 500
CUSTOMER_TELEGRAM_ID = 7001


class UserDeleteCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        # Taps come faster than a person's; the flood guard would drop them.
        patcher = patch("app.bot.middlewares._rate_limited", MagicMock(return_value=False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sim = ChatSim(OWNER_TELEGRAM_ID)
        await self.sim.start(owner=True)
        self.addAsyncCleanup(self.sim.stop)
        async with self.sim.Session() as session:
            await add_rows(session, [
                BotUser(id=CUSTOMER_ID, telegram_id=CUSTOMER_TELEGRAM_ID, referral_code="cust500", full_name="Customer"),
            ])
            await session.commit()
        self.notices: list[dict[str, Any]] = []
        notify = patch("app.services.notifications.notify_account_edit", AsyncMock(side_effect=self._record_notice))
        notify.start()
        self.addCleanup(notify.stop)
        await self.sim.type("/start")

    async def _record_notice(self, session: Any, *, user: BotUser, event: str, reason: str | None = None,
                             **_: Any) -> dict[str, bool]:
        still_there = await session.get(BotUser, user.id) is not None
        self.notices.append({"user": user.id, "event": event, "reason": reason, "user_still_there": still_there})
        return {"subject": True, "admins": False}

    def latest(self) -> Shown:
        return [shown for shown in self.sim.telegram.visible() if shown.from_bot][-1]

    async def forge(self, data: str) -> None:
        await self.sim._tap(self.latest(), data)

    async def customer_exists(self) -> bool:
        async with self.sim.Session() as session:
            return await session.get(BotUser, CUSTOMER_ID) is not None

    async def open_reason_prompt(self) -> None:
        await self.forge(f"adm:users:delask:{CUSTOMER_ID}")
        await self.sim.tap("نوشتن علت حذف")


class UserDeleteTests(UserDeleteCase):
    async def test_the_confirm_card_says_a_reason_comes_next(self) -> None:
        await self.forge(f"adm:users:delask:{CUSTOMER_ID}")
        self.assertIn("علت حذف پرسیده می‌شود", self.latest().text)
        self.assertIn(f"adm:users:del:{CUSTOMER_ID}", [data for row in self.latest().inline for _, data in row])

    async def test_confirming_asks_for_a_reason_and_deletes_nothing(self) -> None:
        await self.open_reason_prompt()
        self.assertIn("علت حذف کامل کاربر", self.latest().text)
        self.assertTrue(await self.customer_exists())
        self.assertEqual(self.notices, [])

    async def test_a_too_short_reason_is_asked_again(self) -> None:
        await self.open_reason_prompt()
        await self.sim.type("ab")
        self.assertIn("حداقل ۳ کاراکتر", self.latest().text)
        self.assertTrue(await self.customer_exists())
        self.assertEqual(self.notices, [])

    async def test_the_reason_reaches_the_customer_before_the_row_is_removed(self) -> None:
        await self.open_reason_prompt()
        await self.sim.type("spam account")
        self.assertFalse(await self.customer_exists())
        self.assertEqual(self.notices, [
            {"user": CUSTOMER_ID, "event": "user_delete", "reason": "spam account", "user_still_there": True},
        ])
        self.assertIn("spam account", self.latest().text)

    async def test_the_outcome_carries_no_reply_keyboard(self) -> None:
        await self.open_reason_prompt()
        start = len(self.sim.telegram.requests)
        await self.sim.type("spam account")
        markups = [getattr(r, "reply_markup", None) for r in self.sim.telegram.requests[start:]]
        self.assertFalse([m for m in markups if isinstance(m, ReplyKeyboardMarkup)])
        self.assertIn("spam account", self.latest().text)

    async def test_cancel_keeps_the_customer(self) -> None:
        await self.open_reason_prompt()
        await self.sim.type("انصراف")
        self.assertTrue(await self.customer_exists())
        self.assertEqual(self.notices, [])


if __name__ == "__main__":
    unittest.main()
