"""Staff order, payment and ticket notices go out as rich cards, and review cards stay rich after a decision."""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import sqlalchemy as sa
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import (
    RichTextButton,
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    InputRichMessage,
)
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select

from app.db.models import Order, OrderStatus, Payment, PaymentReviewMessage
from app.services import notifications
from app.services.notifications import PENDING_REVIEW_HINT, notify_new_subscription
from app.services.orders import approve_payment, reject_payment
from app.services.payment_review_messages import append_to_rich_review_card
from app.services.staff_notice_card import NoticeCard, NoticeRow, rich_from_json, rich_to_json
from tests.postgres_support import scoped_sync_engine
from tests.test_delivery_and_review_message_sync import AsyncDatabaseTest

ROOT = Path(__file__).resolve().parents[1]
REFUSED = TelegramBadRequest(method=MagicMock(), message="rich messages are not supported")


def _cell_text(cell) -> str:
    text = cell.text
    if isinstance(text, str):
        return text
    # A copyable value is a copy button labelled with the value.
    return text.button.text if isinstance(text, RichTextButton) else text.text


def _table(rich: InputRichMessage) -> dict[str, str]:
    (table,) = [block for block in rich.blocks if isinstance(block, InputRichBlockTable)]
    return {_cell_text(row[0]).replace(" ", " "): _cell_text(row[1]) for row in table.cells}


def _paragraphs(rich: InputRichMessage) -> list[str]:
    return [str(block.text) for block in rich.blocks if isinstance(block, InputRichBlockParagraph)]


class NoticeCardTests(unittest.TestCase):
    CARD = NoticeCard(
        "⏳ نیاز به تأیید",
        [
            NoticeRow("🧾", "پرداخت", "#12"),
            NoticeRow("👤", "کاربر", "<b>Ali 2</b>", verbatim=True),
            NoticeRow("🔗", "یوزرنیم", "@ali_99", ltr=True),
        ],
        notes=["<b>بررسی</b> &amp; تأیید", ""],
        photo="receipt-file",
    )

    def test_hostile_names_are_escaped_in_the_text_and_never_markup_in_the_rich_card(self) -> None:
        self.assertIn("&lt;b&gt;Ali 2&lt;/b&gt;", self.CARD.text())
        self.assertNotIn("<b>Ali", self.CARD.text())
        self.assertIn("<b>Ali 2</b>", _table(self.CARD.rich())["👤 کاربر"])

    def test_names_keep_their_digits_and_numbers_show_persian_digits(self) -> None:
        rows = _table(self.CARD.rich())
        self.assertIn("#۱۲", rows["🧾 پرداخت"])
        self.assertIn("Ali 2", rows["👤 کاربر"])
        self.assertIn("@ali_99", rows["🔗 یوزرنیم"])

    def test_the_receipt_sits_under_the_title_and_notes_follow_the_table_as_plain_text(self) -> None:
        blocks = self.CARD.rich().blocks
        self.assertIsInstance(blocks[0], InputRichBlockSectionHeading)
        self.assertEqual(blocks[1].photo.media, "receipt-file")
        self.assertIsInstance(blocks[2], InputRichBlockTable)
        self.assertEqual([text.strip("‏") for text in _paragraphs(self.CARD.rich())], ["بررسی & تأیید"])

    def test_the_text_card_is_the_html_layout_staff_had_before(self) -> None:
        text = self.CARD.text()
        self.assertIn("<b>⏳ نیاز به تأیید</b>", text)
        self.assertIn("🧾 <b>پرداخت:</b> #12", text)
        self.assertTrue(text.rstrip().endswith("<b>بررسی</b> &amp; تأیید"))

    def test_a_stored_card_is_rebuilt_from_json_and_a_broken_one_is_ignored(self) -> None:
        self.assertEqual(rich_from_json(rich_to_json(self.CARD.rich())), self.CARD.rich())
        with self.assertLogs("app.services.staff_notice_card", level="WARNING"):
            self.assertIsNone(rich_from_json("{broken"))
        self.assertIsNone(rich_from_json(None))


class RichReviewCardTests(AsyncDatabaseTest):
    """Through the real fan-out and review sync, with a bot whose chats show rich cards."""

    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.bot.send_rich_message = AsyncMock(side_effect=self._send_rich)

    async def _send_rich(self, chat_id, *, rich_message, **kwargs):
        return SimpleNamespace(
            message_id=chat_id + 1000, chat=SimpleNamespace(id=chat_id), photo=None, html_text="",
            rich_message=rich_message,
        )

    def _edits(self) -> list[InputRichMessage]:
        return [call.kwargs["rich_message"] for call in self.bot.edit_message_text.await_args_list]

    async def test_the_pending_card_goes_out_rich_with_the_receipt_and_is_remembered_as_rich(self) -> None:
        await self._notify(photo=True)
        self.bot.send_photo.assert_not_awaited()
        self.bot.send_message.assert_not_awaited()
        rich = self.bot.send_rich_message.await_args.kwargs["rich_message"]
        self.assertTrue(any(isinstance(block, InputRichBlockPhoto) for block in rich.blocks))
        self.assertTrue(any(PENDING_REVIEW_HINT in text for text in _paragraphs(rich)))
        async with self.Session() as session:
            rows = (await session.execute(select(PaymentReviewMessage))).scalars().all()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row.rich and not row.is_photo for row in rows))
        self.assertTrue(all("نیاز به تأیید" in row.text for row in rows), "the text form is kept for a fallback edit")

    async def test_approval_edits_every_rich_copy_as_rich_with_the_reviewer(self) -> None:
        await self._notify(photo=True)
        async with self.Session() as session:
            await approve_payment(session, await session.get(Payment, self.payment_id), 201, bot=self.bot)
        edits = self._edits()
        self.assertEqual({c.kwargs["chat_id"] for c in self.bot.edit_message_text.await_args_list}, {201, 202})
        for rich in edits:
            self.assertEqual(rich.blocks[0].text, "✅ پرداخت تأیید شد")
            self.assertTrue(any(isinstance(block, InputRichBlockPhoto) for block in rich.blocks))
            paragraphs = _paragraphs(rich)
            self.assertFalse(any(PENDING_REVIEW_HINT in text for text in paragraphs))
            self.assertIn("تأیید شد توسط علی <ادمین>", paragraphs[-1])
        self.bot.edit_message_caption.assert_not_awaited()

    async def test_a_rejection_note_is_shown_as_plain_text_on_the_rich_card(self) -> None:
        await self._notify()
        async with self.Session() as session:
            await reject_payment(session, await session.get(Payment, self.payment_id), 202, bot=self.bot, note="خوانا نبود <b>")
        for rich in self._edits():
            self.assertEqual(rich.blocks[0].text, "❌ پرداخت رد شد")
            self.assertIn("خوانا نبود <b>", _paragraphs(rich)[-1])

    async def test_a_refused_rich_edit_falls_back_to_the_stored_text(self) -> None:
        await self._notify()

        async def edit(**kwargs):
            if "rich_message" in kwargs:
                raise REFUSED

        self.bot.edit_message_text.side_effect = edit
        async with self.Session() as session:
            await approve_payment(session, await session.get(Payment, self.payment_id), 201, bot=self.bot)
        texts = [c.kwargs["text"] for c in self.bot.edit_message_text.await_args_list if "text" in c.kwargs]
        self.assertEqual(len(texts), 2)
        self.assertTrue(all("تأیید شد توسط علی &lt;ادمین&gt;" in text for text in texts))

    async def test_a_resume_result_is_added_under_the_rich_recovery_card_only_for_its_own_bot(self) -> None:
        await self._notify()
        async with self.Session() as session:
            added = await append_to_rich_review_card(session, self.bot, chat_id=201, message_id=1201, note_html="\n✅ <b>ادامه داده شد</b>")
            other_bot = MagicMock(id=999, edit_message_text=AsyncMock())
            foreign = await append_to_rich_review_card(session, other_bot, chat_id=201, message_id=1201, note_html="x")
            missing = await append_to_rich_review_card(session, self.bot, chat_id=201, message_id=5, note_html="x")
        self.assertTrue(added)
        self.assertFalse(foreign)
        self.assertFalse(missing)
        other_bot.edit_message_text.assert_not_awaited()
        call = self.bot.edit_message_text.await_args
        self.assertIsNone(call.kwargs["reply_markup"])
        self.assertIn("ادامه داده شد", _paragraphs(call.kwargs["rich_message"])[-1])
        self.assertNotIn("<b>", _paragraphs(call.kwargs["rich_message"])[-1])

    async def test_a_delivered_order_reaches_staff_as_a_rich_table(self) -> None:
        async with self.Session() as session:
            order = Order(user_id=self.user_id, amount=25_000, status=OrderStatus.DELIVERED.value)
            session.add(order)
            await session.commit()
            dispatch = AsyncMock(return_value=1)
            with patch.object(notifications, "_dispatch_dual_notify", dispatch), \
                    patch.object(notifications, "get_settings", return_value=SimpleNamespace(currency="تومان")):
                await notify_new_subscription(self.bot, session, order=order, user_tg_id=100, plan_name="<i>طلایی</i>")
        kwargs = dispatch.await_args.kwargs
        rows = _table(kwargs["rich"])
        self.assertIn(f"#{order.id}".translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")), rows["🧾 سفارش"])
        self.assertIn("<i>طلایی</i>", rows["💎 پلن"])
        self.assertIn("&lt;i&gt;طلایی&lt;/i&gt;", dispatch.await_args.args[3])


class CustomerTicketReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_chat_that_refuses_rich_gets_the_reply_as_text(self) -> None:
        bot = AsyncMock()
        bot.send_rich_message.side_effect = REFUSED
        card = NoticeCard("💬 پاسخ پشتیبانی", [NoticeRow("💬", "پیام", "<script>", verbatim=True)])
        await notifications._send_card(bot, 7, card, None)
        self.assertIn("&lt;script&gt;", bot.send_message.await_args.args[1])

    async def test_a_rich_reply_is_not_sent_again_as_text(self) -> None:
        bot = AsyncMock()
        await notifications._send_card(bot, 7, NoticeCard("t", [NoticeRow("a", "b", "c")]), None)
        bot.send_rich_message.assert_awaited_once()
        bot.send_message.assert_not_awaited()


class ReviewRichMigrationTests(unittest.TestCase):
    def _load(self, name: str):
        spec = importlib.util.spec_from_file_location(name, ROOT / f"alembic/versions/{name}.py")
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module

    def test_upgrade_twice_keeps_rows_and_downgrade_drops_only_the_column(self) -> None:
        table = self._load("0035_payment_review_messages")
        column = self._load("0159_payment_review_rich")
        engine = scoped_sync_engine()
        try:
            with engine.begin() as conn:
                sa.Table("payments", sa.MetaData(), sa.Column("id", sa.Integer, primary_key=True)).create(conn)
                conn.execute(sa.text("INSERT INTO payments (id) VALUES (1)"))
                with Operations.context(MigrationContext.configure(conn)):
                    table.upgrade()
                conn.execute(sa.text(
                    "INSERT INTO payment_review_messages (bot_id, chat_id, message_id, payment_id, text, is_photo) "
                    "VALUES (1, 2, 3, 1, 'card', false)"
                ))
                with Operations.context(MigrationContext.configure(conn)):
                    column.upgrade()
                    column.upgrade()
                self.assertIsNone(conn.execute(sa.text("SELECT rich FROM payment_review_messages")).scalar())
                with Operations.context(MigrationContext.configure(conn)):
                    column.downgrade()
                    column.downgrade()
                columns = {c["name"] for c in sa.inspect(conn).get_columns("payment_review_messages")}
                self.assertNotIn("rich", columns)
                self.assertEqual(conn.execute(sa.text("SELECT text FROM payment_review_messages")).scalar(), "card")
        finally:
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
