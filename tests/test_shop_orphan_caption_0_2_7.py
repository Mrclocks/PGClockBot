"""Shop entry must not spam orphan «فروشگاه:» chrome captions."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch


class ShopOrphanCaptionTests(unittest.IsolatedAsyncioTestCase):
    async def test_present_send_stale_classic_no_chrome_followup(self):
        """Option B: classic setting must not spawn lasting shop reply chrome."""
        from app.bot.handlers.shop import present_shop_kind_picker

        message = AsyncMock()
        message.answer = AsyncMock(return_value=AsyncMock())

        with patch(
            "app.bot.handlers.shop.kb.shop_kind_keyboard", return_value="INLINE"
        ):
            await present_shop_kind_picker(
                message,
                ui={"nav_mode": "classic"},
                body="body",
                fixed_on=True,
                trial_on=False,
                custom_on=False,
                wholesale_on=False,
                mode="send",
            )

        self.assertEqual(message.answer.await_count, 1)
        self.assertEqual(
            message.answer.await_args.kwargs.get("reply_markup"), "INLINE"
        )

    async def test_present_send_inline_nav_no_chrome_followup(self):
        from app.bot.handlers.shop import present_shop_kind_picker

        message = AsyncMock()
        message.answer = AsyncMock(return_value=AsyncMock())

        with patch(
            "app.bot.handlers.shop.kb.shop_kind_keyboard", return_value="INLINE"
        ):
            await present_shop_kind_picker(
                message,
                ui={"nav_mode": "inline"},
                body="body",
                fixed_on=True,
                trial_on=False,
                custom_on=False,
                wholesale_on=False,
                mode="send",
            )

        self.assertEqual(message.answer.await_count, 1)
        self.assertEqual(
            message.answer.await_args.kwargs.get("reply_markup"), "INLINE"
        )

    async def test_present_edit_does_not_answer_chrome_caption(self):
        from app.bot.handlers.shop import present_shop_kind_picker

        message = AsyncMock()
        message.answer = AsyncMock()
        with patch("app.bot.handlers.shop.safe_edit_text", new_callable=AsyncMock) as edit:
            with patch(
                "app.bot.handlers.shop.kb.shop_kind_keyboard", return_value="INLINE"
            ):
                await present_shop_kind_picker(
                    message,
                    ui={},
                    body="body",
                    fixed_on=True,
                    trial_on=False,
                    custom_on=False,
                    wholesale_on=False,
                    mode="edit",
                )
        edit.assert_awaited_once()
        message.answer.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
