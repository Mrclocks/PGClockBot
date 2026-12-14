"""Staff notices that used to go out as plain text are rich cards with copy buttons, and escape names."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage
from aiogram.types import InputRichBlockButtons, InputRichMessage

from app.db.models import BotUser
from app.services import notifications, pg_link_alerts
from app.services.notifications import account_edit_admin_card, wireguard_missing_card
from app.services.outage_reports import IncidentStats, TagCount, incident_alert_card
from app.services.service_import_notify import service_import_card
from app.services.staff_notice_card import NoticeCard, NoticeRow, send_notice_card

HOSTILE = "<b>x</b>"
RICH_REFUSED = TelegramBadRequest(method=SendMessage(chat_id=1, text="x"), message="rich messages are not supported")


def _copied(rich: InputRichMessage) -> list[str]:
    return [
        button.copy_text.text
        for block in rich.blocks
        if isinstance(block, InputRichBlockButtons)
        for button in block.buttons
    ]


def _user(**extra: object) -> BotUser:
    return BotUser(id=4, telegram_id=4004, full_name=HOSTILE, username="cust_4", role="user", **extra)


class CardContentTests(unittest.TestCase):
    def test_service_import_card_copies_the_panel_username_and_customer_ids(self) -> None:
        card = service_import_card(user=_user(), panel_username="old_user_7", request_id=12)
        self.assertEqual(sorted(_copied(card.rich())), ["4004", "@cust_4", "old_user_7"])
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", card.text())
        self.assertNotIn(HOSTILE, card.text())

    def test_wireguard_card_copies_the_service_username(self) -> None:
        card = wireguard_missing_card("no conf", username="wg_user")
        self.assertEqual(_copied(card.rich()), ["wg_user"])

    def test_account_edit_card_shows_the_change_and_escapes_the_actor(self) -> None:
        card = account_edit_admin_card(
            event="role", user=_user(), old_role="user", new_role="reseller", actor="<a>", reason="r <i>"
        )
        text = card.text()
        self.assertIn("&lt;a&gt;", text)
        self.assertIn("r &lt;i&gt;", text)
        self.assertNotIn("<a>", text)
        self.assertEqual(sorted(_copied(card.rich())), ["4004", "@cust_4"])

    def test_outage_card_copies_the_config_and_escapes_operator_names(self) -> None:
        incident = SimpleNamespace(status="open", host_name="NL-1", pg_host_id=3)
        stats = IncidentStats(customers=2, operators=[TagCount("x", HOSTILE, 2)])
        card = incident_alert_card(incident, stats, window_minutes=60)
        self.assertEqual(_copied(card.rich()), ["NL-1"])
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", card.text())
        self.assertIn("۲ مشتری", card.text())

    def test_link_down_card_copies_the_panel_address(self) -> None:
        settings = SimpleNamespace(pg_base_url="https://panel.example:8000")
        with patch.object(pg_link_alerts, "get_settings", return_value=settings):
            card = pg_link_alerts.compose_down_card(failure_kind="timeout")
        self.assertIn("https://panel.example:8000", _copied(card.rich()))


class SendTests(unittest.IsolatedAsyncioTestCase):
    CARD = NoticeCard("t", [NoticeRow("🆔", "آیدی", "5", code=True)])

    async def test_a_card_goes_out_rich_and_only_falls_back_to_text_when_refused(self) -> None:
        bot = MagicMock(send_rich_message=AsyncMock(), send_message=AsyncMock())
        await send_notice_card(bot, 7, self.CARD)
        bot.send_message.assert_not_awaited()
        bot.send_rich_message.side_effect = RICH_REFUSED
        await send_notice_card(bot, 7, self.CARD)
        self.assertIn("<code>5</code>", bot.send_message.await_args.args[1])

    async def test_account_edit_reaches_the_admins_as_a_rich_card(self) -> None:
        bot = MagicMock(send_rich_message=AsyncMock(), send_message=AsyncMock(), session=MagicMock(close=AsyncMock()))
        with (
            patch.object(notifications, "_send_to_user_chat", AsyncMock(return_value=True)),
            patch.object(notifications, "notify_enabled", AsyncMock(return_value=True)),
            patch.object(notifications, "get_settings", return_value=SimpleNamespace(admin_ids=[9])),
            patch("app.bot.create_bot", return_value=bot),
        ):
            result = await notifications.notify_account_edit(MagicMock(), user=_user(), event="block")
        self.assertTrue(result["admins"])
        self.assertEqual(sorted(_copied(bot.send_rich_message.await_args.kwargs["rich_message"])), ["4004", "@cust_4"])
        bot.send_message.assert_not_awaited()

    async def test_link_alert_goes_out_rich_with_its_buttons(self) -> None:
        bot = MagicMock(send_rich_message=AsyncMock(), send_message=AsyncMock(), session=MagicMock(close=AsyncMock()))
        card = NoticeCard("t", [])
        with (
            patch("app.bot.create_bot", return_value=bot),
            patch.object(pg_link_alerts, "get_settings", return_value=SimpleNamespace(admin_ids=[9])),
        ):
            sent = await pg_link_alerts._send_to_owners(card.text(), is_down=True, rich=card.rich())
        self.assertEqual(sent, 1)
        self.assertIsNotNone(bot.send_rich_message.await_args.kwargs["reply_markup"])
        bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
