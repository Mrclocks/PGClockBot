"""The new-user entry request reaches admins as a rich card, and a decision removes every copy of it."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import InputRichBlockTable

from app.db.models import BotChatMessage, BotUser
from app.services import entry_approval_notify
from app.services.entry_approval import Decision
from app.services.entry_approval_notify import decided_card, notify_admins, replace_key, request_card, settle_admin_cards
from app.services.replaceable_notices import KIND_NOTICE
from tests.test_replaceable_notices import NOW, NoticeCase, fake_bot, sent


def _rows(rich) -> dict[str, str]:
    (table,) = [block for block in rich.blocks if isinstance(block, InputRichBlockTable)]
    out = {}
    for label, value in table.cells:
        text = value.text if isinstance(value.text, str) else value.text.text
        out[str(label.text).replace(" ", " ")] = text
    return out


class EntryCardTests(unittest.TestCase):
    USER = BotUser(id=2, telegram_id=102, full_name="<b>x</b>", username="a<b")

    def test_hostile_names_stay_plain_in_the_rich_card_and_escaped_in_the_text(self) -> None:
        card = request_card(self.USER, shop_key=0, phone="+98<912>")
        rows = _rows(card.rich())
        self.assertIn("<b>x</b>", rows["👤 کاربر"])
        self.assertIn("+98<912>", rows["📱 شماره تماس"])
        self.assertIn("a<b", rows["🔗 یوزرنیم"])
        self.assertIn("102", rows["🆔 آیدی"])
        self.assertNotIn("<b>x</b>", card.text())

    def test_the_decided_card_says_the_result_and_who_decided(self) -> None:
        rows = _rows(decided_card(self.USER, "rejected", actor="<i>admin</i>").rich())
        self.assertIn("❌ رد شد", rows["📌 نتیجه"])
        self.assertIn("<i>admin</i>", rows["🧑‍💼 توسط"])


class EntryRequestDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_request_goes_to_the_dispatcher_with_its_rich_card_and_replace_key(self) -> None:
        dispatch = AsyncMock(return_value=1)
        user = BotUser(id=2, telegram_id=102, full_name="Ali")
        with patch.object(entry_approval_notify, "_dispatch_dual_notify", dispatch):
            await notify_admins(MagicMock(), MagicMock(), user=user, approval_id=9, shop_key=5)
        kwargs = dispatch.await_args.kwargs
        self.assertEqual(kwargs["replace_key"], replace_key(9))
        self.assertEqual(kwargs["ticket_reseller_id"], 5)
        self.assertIn("Ali", _rows(kwargs["rich"])["👤 کاربر"])


def _refusal(text: str) -> TelegramBadRequest:
    return TelegramBadRequest(method=MagicMock(), message=text)


class SettleTests(NoticeCase):
    async def _settle(self, bot, tapped=None) -> None:
        async with self.Session() as session:
            session.add(BotUser(id=2, telegram_id=102, referral_code="c2", full_name="Ali"))
            session.add_all(
                BotChatMessage(bot_id=1, chat_id=chat, message_id=chat + 1, kind=KIND_NOTICE, sent_at=NOW,
                               replace_key=replace_key(9))
                for chat in (10, 20)
            )
            await session.commit()
            decision = Decision(approval_id=9, user_id=2, shop_key=0, status="approved")
            await settle_admin_cards(session, bot, decision, actor="owner", tapped=tapped)

    def _deleted(self, bot) -> list[tuple[int, int]]:
        return sorted((c.kwargs["chat_id"], c.kwargs["message_id"]) for c in bot.delete_message.await_args_list)

    async def test_a_decision_deletes_every_copy(self) -> None:
        bot = fake_bot()
        await self._settle(bot)
        self.assertEqual(self._deleted(bot), [(10, 11), (20, 21)])
        bot.edit_message_text.assert_not_awaited()
        self.assertEqual(await self.stored(), [])

    async def test_the_tapped_card_is_deleted_once_even_when_it_was_not_recorded(self) -> None:
        bot = fake_bot()
        await self._settle(bot, tapped=sent(30, 5))
        self.assertEqual(self._deleted(bot), [(10, 11), (20, 21), (30, 5)])
        bot = fake_bot()
        async with self.Session() as session:
            decision = Decision(approval_id=9, user_id=2, shop_key=0, status="approved")
            await settle_admin_cards(session, bot, decision, actor="owner", tapped=sent(10, 11))
        self.assertEqual(self._deleted(bot), [(10, 11)])

    async def test_a_copy_too_old_to_delete_shows_the_decision_without_buttons(self) -> None:
        bot = fake_bot()
        bot.delete_message.side_effect = _refusal("message can't be deleted")
        await self._settle(bot)
        calls = bot.edit_message_text.await_args_list
        self.assertEqual({c.kwargs["chat_id"] for c in calls}, {10, 20})
        for call in calls:
            self.assertIsNone(call.kwargs["reply_markup"])
            self.assertIn("✅ تأیید شد", _rows(call.kwargs["rich_message"])["📌 نتیجه"])

    async def test_an_old_copy_that_refuses_the_rich_edit_gets_the_text(self) -> None:
        bot = fake_bot()
        bot.delete_message.side_effect = _refusal("message can't be deleted")

        async def edit(**kwargs):
            if "rich_message" in kwargs:
                raise _refusal("rich messages are not supported")

        bot.edit_message_text.side_effect = edit
        await self._settle(bot)
        texts = [c.kwargs["text"] for c in bot.edit_message_text.await_args_list if "text" in c.kwargs]
        self.assertEqual(len(texts), 2)
        self.assertTrue(all("✅ تأیید شد" in text for text in texts))


if __name__ == "__main__":
    unittest.main()
