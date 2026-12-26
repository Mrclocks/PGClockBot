"""A decided reseller application leaves the admin chats; the review screen of the list shows the outcome."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import admin
from app.services import reseller_app_notices as notices
from app.services.replaceable_notices import application_replace_key
from app.services.staff_notice_card import NoticeCard
from tests.test_replaceable_notices import NoticeCase, fake_bot, sent

APP_ID = 9


class ReviewCardTests(NoticeCase):
    async def send(self, bot: MagicMock) -> None:
        with patch.object(notices, "get_settings", return_value=SimpleNamespace(admin_ids=[10, 20])), patch.object(
            notices, "send_notice_card", AsyncMock(side_effect=[sent(10, 5), sent(20, 6)])
        ):
            async with self.Session() as session:
                await notices.send_review_card(session, bot, NoticeCard("t", []), app_id=APP_ID, markup=None)

    async def finish(self, bot: MagicMock, tapped: SimpleNamespace) -> tuple[MagicMock, AsyncMock]:
        callback = MagicMock(bot=bot, message=tapped, answer=AsyncMock())
        with patch.object(admin, "safe_edit_text", AsyncMock()) as edited:
            async with self.Session() as session:
                await admin._finish_resapp(callback, session, APP_ID, "outcome")
        return callback, edited

    async def test_deciding_on_the_notice_deletes_every_copy(self) -> None:
        bot = fake_bot()
        await self.send(bot)
        self.assertEqual({row[3] for row in await self.stored()}, {application_replace_key(APP_ID)})
        callback, edited = await self.finish(bot, sent(10, 5))
        self.assertEqual({c.kwargs["chat_id"] for c in bot.delete_message.await_args_list}, {10, 20})
        edited.assert_not_awaited()
        self.assertEqual(callback.answer.await_args.args[0], "outcome")
        self.assertEqual(await self.stored(), [])

    async def test_deciding_on_the_list_screen_keeps_the_screen_and_deletes_the_notices(self) -> None:
        bot = fake_bot()
        await self.send(bot)
        screen = sent(10, 99)
        _callback, edited = await self.finish(bot, screen)
        self.assertEqual({c.kwargs["message_id"] for c in bot.delete_message.await_args_list}, {5, 6})
        self.assertIs(edited.await_args.args[0], screen)

    async def test_another_applications_notice_stays(self) -> None:
        bot = fake_bot()
        await self.send(bot)
        async with self.Session() as session:
            await notices.remove_review_cards(session, APP_ID + 1, "outcome", bot=bot)
        bot.delete_message.assert_not_awaited()
