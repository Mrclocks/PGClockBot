"""Shop kind/category inline keyboard must appear on the shop bubble."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch


class ShopCategoryDisplayFixTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_mode_stale_classic_single_inline(self):
        """Option B: nav_mode=classic no longer attaches shop reply chrome."""
        from app.bot.handlers.shop import present_shop_kind_picker

        message = AsyncMock()
        message.answer = AsyncMock(return_value=AsyncMock())

        with patch(
            "app.bot.handlers.shop.kb.shop_kind_keyboard", return_value="INLINE"
        ):
            await present_shop_kind_picker(
                message,
                ui={"nav_mode": "classic"},
                body="ابتدا دسته را انتخاب کنید",
                fixed_on=True,
                trial_on=False,
                custom_on=False,
                wholesale_on=False,
                categories=[object()],
                mode="send",
            )

        self.assertEqual(message.answer.await_count, 1)
        self.assertEqual(
            message.answer.await_args.kwargs.get("reply_markup"), "INLINE"
        )

    async def test_send_mode_inline_nav_single_message(self):
        from app.bot.handlers.shop import present_shop_kind_picker

        message = AsyncMock()
        message.answer = AsyncMock(return_value=AsyncMock())

        with patch(
            "app.bot.handlers.shop.kb.shop_kind_keyboard", return_value="INLINE"
        ):
            await present_shop_kind_picker(
                message,
                ui={"nav_mode": "inline"},
                body="ابتدا دسته را انتخاب کنید",
                fixed_on=True,
                trial_on=False,
                custom_on=False,
                wholesale_on=False,
                categories=[object()],
                mode="send",
            )

        self.assertEqual(message.answer.await_count, 1)
        self.assertEqual(
            message.answer.await_args.kwargs.get("reply_markup"), "INLINE"
        )

    async def test_edit_mode_still_edits_inline(self):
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
        self.assertEqual(edit.await_args.kwargs.get("reply_markup"), "INLINE")
        message.answer.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
