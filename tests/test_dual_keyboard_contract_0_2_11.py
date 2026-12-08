"""Option B nav contract: inline-only content; lasting main ReplyKeyboard only."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock



class PresentInlineOnlyHelperTests(unittest.IsolatedAsyncioTestCase):
    async def test_present_sends_single_inline_message(self):
        from app.bot.nav_inline import present_inline_only

        message = AsyncMock()
        message.answer = AsyncMock(return_value=MagicMock())
        await present_inline_only(
            message,
            text="BODY",
            inline="INLINE",
        )
        self.assertEqual(message.answer.await_count, 1)
        self.assertEqual(
            message.answer.await_args.kwargs.get("reply_markup"), "INLINE"
        )
        self.assertEqual(message.answer.await_args.args[0], "BODY")


if __name__ == "__main__":
    unittest.main()
