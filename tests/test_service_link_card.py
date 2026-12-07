"""«لینک و QR» of a service: one throwaway rich card (title, QR, link) whose back button restores the service."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import (
    InputRichBlockButtons,
    InputRichBlockParagraph,
    InputRichBlockPhoto,
    InputRichBlockSectionHeading,
    InlineKeyboardMarkup,
    RichTextCode,
)

from app.bot.handlers import services
from app.services import subscription_link_card as link_card
from app.services.delivery import RichDeliveryOutcome
from app.services.delivery_card import LINK_HEADING, LINK_HEADING_WITH_COPY
from app.services.rich_report import COPY_TEXT_LIMIT

SUB_URL = "https://p.example:8000/sub/tok123"
QR_PNG = b"\x89PNG-fake"
UI = {"btn_back": "🔙 برگرد"}


def blocks_of(kind, rich) -> list:
    return [block for block in rich.blocks if isinstance(block, kind)]


def link_text(rich) -> str:
    (paragraph,) = blocks_of(InputRichBlockParagraph, rich)
    return "".join(getattr(part, "text", part) for part in paragraph.text)


class LinkCardLayoutTests(unittest.TestCase):
    def test_the_card_holds_only_the_title_the_qr_and_the_link_with_its_copy_button(self) -> None:
        rich = link_card.build_link_card_rich(SUB_URL, QR_PNG, show_link=True)
        kinds = [type(block) for block in rich.blocks]
        self.assertEqual(
            kinds, [InputRichBlockSectionHeading, InputRichBlockPhoto, InputRichBlockParagraph, InputRichBlockButtons]
        )
        self.assertEqual(rich.blocks[0].text, link_card.LINK_CARD_TITLE)
        self.assertIn(LINK_HEADING_WITH_COPY, link_text(rich))
        code = [part for part in rich.blocks[2].text if isinstance(part, RichTextCode)]
        self.assertEqual([part.text for part in code], [SUB_URL])
        (copy,) = rich.blocks[3].buttons
        self.assertEqual(copy.copy_text.text, SUB_URL)
        self.assertTrue(rich.is_rtl)

    def test_a_shop_that_hides_the_link_shows_the_qr_alone(self) -> None:
        rich = link_card.build_link_card_rich(SUB_URL, QR_PNG, show_link=False)
        self.assertEqual([type(block) for block in rich.blocks], [InputRichBlockSectionHeading, InputRichBlockPhoto])

    def test_without_a_qr_the_link_is_still_shown(self) -> None:
        rich = link_card.build_link_card_rich(SUB_URL, None, show_link=True)
        self.assertEqual(blocks_of(InputRichBlockPhoto, rich), [])
        self.assertIn(SUB_URL, link_text(rich))

    def test_a_link_too_long_to_copy_has_no_copy_button(self) -> None:
        long_url = "https://p.example/sub/" + "a" * COPY_TEXT_LIMIT
        rich = link_card.build_link_card_rich(long_url, QR_PNG, show_link=True)
        self.assertEqual(blocks_of(InputRichBlockButtons, rich), [])
        self.assertIn(LINK_HEADING, link_text(rich))
        self.assertNotIn(LINK_HEADING_WITH_COPY, link_text(rich))

    def test_a_link_is_shown_as_written_not_escaped(self) -> None:
        url = "https://p.example/sub/a?x=1&y=<2>"
        self.assertIn(url, link_text(link_card.build_link_card_rich(url, None, show_link=True)))

    def test_an_empty_card_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            link_card.build_link_card_rich("", QR_PNG, show_link=True)
        with self.assertRaises(ValueError):
            link_card.build_link_card_rich(SUB_URL, None, show_link=False)


class SendLinkCardTests(unittest.IsolatedAsyncioTestCase):
    async def send(self, bot, ui: dict | None = None) -> RichDeliveryOutcome:
        with patch.object(link_card, "make_shop_qr", return_value=MagicMock(getvalue=lambda: QR_PNG)) as qr:
            self.qr = qr
            return await link_card.send_link_card(bot, 42, SUB_URL, ui or {}, reply_markup=InlineKeyboardMarkup(inline_keyboard=[]))

    async def test_sent_card_carries_the_qr(self) -> None:
        bot = MagicMock(send_rich_message=AsyncMock())
        self.assertIs(await self.send(bot), RichDeliveryOutcome.SENT)
        rich = bot.send_rich_message.await_args.kwargs["rich_message"]
        self.assertEqual(len(blocks_of(InputRichBlockPhoto, rich)), 1)

    async def test_with_the_qr_off_no_qr_is_drawn(self) -> None:
        bot = MagicMock(send_rich_message=AsyncMock())
        self.assertIs(await self.send(bot, {"qr_enabled": "0"}), RichDeliveryOutcome.SENT)
        self.qr.assert_not_called()
        self.assertEqual(blocks_of(InputRichBlockPhoto, bot.send_rich_message.await_args.kwargs["rich_message"]), [])

    async def test_a_refusal_lets_the_caller_fall_back(self) -> None:
        refused = TelegramBadRequest(method=MagicMock(), message="Bad Request: rich messages are not supported")
        bot = MagicMock(send_rich_message=AsyncMock(side_effect=refused))
        self.assertIs(await self.send(bot), RichDeliveryOutcome.REFUSED)

    async def test_a_timeout_is_unknown_and_not_retried(self) -> None:
        bot = MagicMock(send_rich_message=AsyncMock(side_effect=TelegramNetworkError(method=MagicMock(), message="timeout")))
        self.assertIs(await self.send(bot), RichDeliveryOutcome.UNKNOWN)
        bot.send_rich_message.assert_awaited_once()

    async def test_nothing_to_show_is_a_refusal_without_a_send(self) -> None:
        bot = MagicMock(send_rich_message=AsyncMock())
        outcome = await self.send(bot, {"qr_enabled": "0", "show_sub_link_in_text": "0"})
        self.assertIs(outcome, RichDeliveryOutcome.REFUSED)
        bot.send_rich_message.assert_not_awaited()


def _svc() -> SimpleNamespace:
    return SimpleNamespace(id=7, subscription_url=SUB_URL, pg_username="ali", pg_user_id=None)


class LinkScreenTests(unittest.IsolatedAsyncioTestCase):
    async def open_link(self, outcome: RichDeliveryOutcome, *, photo_sent: bool = True, allowed: bool = True):
        callback = MagicMock(data="svc:link:7", answer=AsyncMock(), message=MagicMock(delete=AsyncMock()), bot=MagicMock())
        session = MagicMock(get=AsyncMock(return_value=_svc()))
        with (
            patch.object(services, "get_all_settings", AsyncMock(return_value=UI)),
            patch.object(services, "customer_may_use_service", AsyncMock(return_value=allowed)),
            patch.object(services, "fetch_live_service_info", AsyncMock(return_value={"status": "active"})) as live,
            patch.object(services, "send_link_card", AsyncMock(return_value=outcome)) as send_card,
            patch.object(services, "send_subscription_qr_photo", AsyncMock(return_value=photo_sent)) as photo,
            patch.object(services, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await services.svc_link(callback, session, SimpleNamespace(id=1, telegram_id=900))
        return SimpleNamespace(callback=callback, send_card=send_card, photo=photo, edit=edit, live=live)

    async def test_the_card_replaces_the_screen_and_only_goes_back(self) -> None:
        run = await self.open_link(RichDeliveryOutcome.SENT)
        args = run.send_card.await_args
        self.assertEqual(args.args[1:3], (900, SUB_URL))
        markup = args.kwargs["reply_markup"]
        self.assertEqual([b.callback_data for row in markup.inline_keyboard for b in row], [f"{services.QR_BACK_PREFIX}7"])
        run.callback.message.delete.assert_awaited_once()
        run.photo.assert_not_awaited()
        run.edit.assert_not_awaited()
        run.live.assert_not_awaited()

    async def test_a_client_without_rich_messages_gets_the_photo_with_the_same_back_button(self) -> None:
        run = await self.open_link(RichDeliveryOutcome.REFUSED)
        markup = run.photo.await_args.kwargs["reply_markup"]
        self.assertEqual([b.callback_data for row in markup.inline_keyboard for b in row], [f"{services.QR_BACK_PREFIX}7"])
        run.callback.message.delete.assert_awaited_once()
        run.edit.assert_not_awaited()

    async def test_neither_card_nor_photo_shows_the_link_as_text(self) -> None:
        run = await self.open_link(RichDeliveryOutcome.REFUSED, photo_sent=False)
        self.assertIn(SUB_URL, run.edit.await_args.args[1])
        run.callback.message.delete.assert_not_awaited()
        run.live.assert_awaited_once()

    async def test_an_unknown_outcome_sends_nothing_else_and_keeps_the_screen(self) -> None:
        run = await self.open_link(RichDeliveryOutcome.UNKNOWN)
        run.photo.assert_not_awaited()
        run.edit.assert_not_awaited()
        run.callback.message.delete.assert_not_awaited()

    async def test_another_customers_service_shows_nothing(self) -> None:
        run = await self.open_link(RichDeliveryOutcome.SENT, allowed=False)
        run.callback.answer.assert_awaited_once_with(services.feedback.NOT_FOUND, show_alert=True)
        run.send_card.assert_not_awaited()
        run.callback.message.delete.assert_not_awaited()


class LinkCardBackTests(unittest.IsolatedAsyncioTestCase):
    async def go_back(self, *, allowed: bool = True, delete_error: Exception | None = None):
        callback = MagicMock(
            data=f"{services.QR_BACK_PREFIX}7",
            answer=AsyncMock(),
            message=MagicMock(delete=AsyncMock(side_effect=delete_error)),
        )
        session = MagicMock(get=AsyncMock(return_value=_svc()))
        card_rich, card_markup = object(), InlineKeyboardMarkup(inline_keyboard=[])
        with (
            patch.object(services, "get_all_settings", AsyncMock(return_value=UI)),
            patch.object(services, "customer_may_use_service", AsyncMock(return_value=allowed)),
            patch.object(services, "fetch_live_service_info", AsyncMock(return_value={"status": "active"})),
            patch.object(services, "with_stored_quota", side_effect=lambda info, _svc: info),
            patch.object(services, "period_view", side_effect=lambda info, _svc: info),
            patch.object(services, "service_card", return_value="card"),
            patch.object(services, "is_service_ended", AsyncMock(return_value=False)),
            patch.object(services, "build_service_card_rich", return_value=card_rich),
            patch.object(services, "service_card_keyboard", return_value=card_markup),
            patch.object(services, "service_has_wireguard", AsyncMock(return_value=False)),
            patch.object(services, "_card_options", AsyncMock(return_value=None)),
            patch.object(services, "answer_rich_or_text", new_callable=AsyncMock) as answer,
            patch.object(services, "safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await services.svc_qr_back(callback, session, SimpleNamespace(id=1, telegram_id=900))
        return SimpleNamespace(callback=callback, answer=answer, edit=edit, rich=card_rich, markup=card_markup)

    async def test_back_drops_the_card_and_sends_the_service_card(self) -> None:
        run = await self.go_back()
        run.callback.message.delete.assert_awaited_once()
        run.answer.assert_awaited_once()
        self.assertIs(run.answer.await_args.kwargs["rich_message"], run.rich)
        self.assertIs(run.answer.await_args.kwargs["reply_markup"], run.markup)
        run.edit.assert_not_awaited()

    async def test_a_card_too_old_to_delete_still_brings_the_service_back(self) -> None:
        refused = TelegramBadRequest(method=MagicMock(), message="Bad Request: message can't be deleted")
        run = await self.go_back(delete_error=refused)
        run.answer.assert_awaited_once()

    async def test_another_customers_service_is_not_shown(self) -> None:
        run = await self.go_back(allowed=False)
        run.callback.answer.assert_awaited_once_with(services.feedback.NOT_FOUND, show_alert=True)
        run.callback.message.delete.assert_not_awaited()
        run.answer.assert_not_awaited()
