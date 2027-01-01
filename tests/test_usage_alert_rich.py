"""Low-time and low-volume alerts as rich messages: what is left first, the shop's text, renewal, safe fallback."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import (
    InputRichBlockFooter,
    InputRichBlockParagraph,
    InputRichBlockSectionHeading,
    InputRichBlockTable,
    RichTextBold,
    RichTextCustomEmoji,
)

from app.services.rich_report import LTR_ISOLATE, POP_ISOLATE
from app.services.rich_text import html_rich_pieces
from app.services.usage_alert_messages import NOT_RENEWABLE_HINT, RENEW_HINT
from app.services.usage_alert_rich import (
    TIME_LEFT_LABEL,
    TRAFFIC_LEFT_LABEL,
    UsageFacts,
    period_traffic,
    send_usage_alert,
    time_left_text,
    traffic_left_text,
    usage_alert_rich,
)
from app.services.usage_alerts import (
    ALERT_TIME,
    ALERT_TRAFFIC,
    AUTO_RENEW_SHORT_WARNING,
    SHORTFALL_LABEL,
    AlertExtras,
    RenewQuote,
)

GB = 1024**3
NOW = datetime(2026, 11, 17, 12, 0, tzinfo=timezone.utc)


def _facts(**overrides) -> UsageFacts:
    values = {
        "service_id": 7,
        "service_name": "12-ali_x",
        "expire": NOW + timedelta(days=3, hours=5),
        "traffic": (40 * GB, 50 * GB),
    }
    values.update(overrides)
    return UsageFacts(**values)


def _blocks(rich, kind) -> list:
    return [block for block in rich.blocks if isinstance(block, kind)]


def _rows(rich) -> dict[str, str]:
    (table,) = _blocks(rich, InputRichBlockTable)
    rows = {}
    for label, value in (row for row in table.cells):
        shown = value.text
        rows[label.text] = getattr(shown, "text", shown)
    return rows


def _rich(kind=ALERT_TRAFFIC, *, ui=None, extras=None, **facts):
    return usage_alert_rich(ui or {}, kind, _facts(**facts), now=NOW, extras=extras or AlertExtras(), renew_button=True)


class LeftTextTests(unittest.TestCase):
    def test_time_left_in_days_and_hours(self):
        self.assertEqual(time_left_text(NOW + timedelta(days=3, hours=5, minutes=9), NOW), "3 روز و 5 ساعت")
        self.assertEqual(time_left_text(NOW + timedelta(days=2), NOW), "2 روز")
        self.assertEqual(time_left_text(NOW + timedelta(hours=4), NOW), "4 ساعت")
        self.assertEqual(time_left_text(NOW + timedelta(minutes=20), NOW), "کمتر از یک ساعت")
        self.assertEqual(time_left_text(NOW - timedelta(minutes=1), NOW), "به پایان رسیده")
        self.assertEqual(time_left_text(None, NOW), "نامحدود")

    def test_traffic_left_is_what_remains_not_used_of_total(self):
        self.assertEqual(traffic_left_text((40 * GB, 50 * GB)), "10 گیگ")
        self.assertEqual(traffic_left_text((60 * GB, 50 * GB)), "0 بایت")
        self.assertEqual(traffic_left_text(None), "نامحدود")

    def test_period_traffic_ignores_unlimited_and_garbage(self):
        service = SimpleNamespace(period_traffic_start=None, period_data_limit=None)
        self.assertIsNone(period_traffic(service, {"data_limit": 0, "used_traffic": 5}))
        self.assertIsNone(period_traffic(service, {"data_limit": "lots", "used_traffic": 5}))


class RichLayoutTests(unittest.TestCase):
    def test_traffic_alert_leads_with_the_volume_left(self):
        rich = _rich(ALERT_TRAFFIC)
        self.assertTrue(rich.is_rtl)
        (heading,) = _blocks(rich, InputRichBlockSectionHeading)
        self.assertIn("حجم", heading.text)
        rows = _rows(rich)
        labels = list(rows)
        self.assertEqual(labels[1], TRAFFIC_LEFT_LABEL)
        self.assertEqual(rows[TRAFFIC_LEFT_LABEL], "۱۰ گیگ")
        self.assertEqual(rows[TIME_LEFT_LABEL], "۳ روز و ۵ ساعت")
        self.assertNotIn("از", repr(rows))

    def test_time_alert_leads_with_the_time_left(self):
        labels = list(_rows(_rich(ALERT_TIME)))
        self.assertEqual(labels[1:3], [TIME_LEFT_LABEL, TRAFFIC_LEFT_LABEL])

    def test_service_name_keeps_its_left_to_right_order(self):
        self.assertEqual(_rows(_rich())["👤 سرویس"], f"{LTR_ISOLATE}12-ali_x{POP_ISOLATE}")

    def test_built_in_text_adds_no_paragraph_and_ends_with_the_next_step(self):
        rich = _rich()
        self.assertEqual(_blocks(rich, InputRichBlockParagraph), [])
        self.assertEqual(_blocks(rich, InputRichBlockFooter)[0].text, RENEW_HINT)

    def test_shop_text_keeps_premium_emoji_and_plain_values(self):
        ui = {"user_alert_traffic_text": '<tg-emoji emoji-id="12">📉</tg-emoji> <b>{service_name}</b>: {traffic_left}'}
        rich = _rich(ui=ui, service_name="<b>x</b>&")
        (paragraph,) = _blocks(rich, InputRichBlockParagraph)
        _mark, emoji, _space, name, text = paragraph.text
        self.assertIsInstance(emoji, RichTextCustomEmoji)
        self.assertEqual(emoji.custom_emoji_id, "12")
        self.assertIsInstance(name, RichTextBold)
        self.assertEqual(name.text, "<b>x</b>&")
        self.assertEqual(text, ": ۱۰ گیگ")
        self.assertFalse(rich.html)

    def test_short_auto_renewal_shows_the_shortfall_and_the_warning(self):
        extras = AlertExtras(renew_shortfalls={7: 3000}, wallet_balances={7: 1000})
        rich = _rich(extras=extras)
        self.assertIn(SHORTFALL_LABEL, _rows(rich))
        self.assertIn(AUTO_RENEW_SHORT_WARNING, [b.text for b in _blocks(rich, InputRichBlockParagraph)])

    def test_renewal_quote_rows_without_a_shortfall(self):
        extras = AlertExtras(renew_quotes={7: RenewQuote(price=2000, balance=5000)})
        rows = _rows(_rich(extras=extras))
        self.assertIn("💳 تمدید همین پلن", rows)
        self.assertNotIn(SHORTFALL_LABEL, rows)

    def test_a_service_that_cannot_be_renewed_gets_no_renewal_rows(self):
        extras = AlertExtras(renew_quotes={7: RenewQuote(price=2000, balance=0)}, not_renewable={7})
        rich = _rich(extras=extras)
        self.assertNotIn("💳 تمدید همین پلن", _rows(rich))
        self.assertEqual(_blocks(rich, InputRichBlockFooter)[0].text, NOT_RENEWABLE_HINT)


class HtmlRichPiecesTests(unittest.TestCase):
    def test_tags_are_dropped_and_entities_decoded(self):
        self.assertEqual(html_rich_pieces("  <b>a</b> &amp; b<br>c "), ["a & b\nc"])

    def test_an_emoji_tag_without_a_numeric_id_stays_text(self):
        self.assertEqual(html_rich_pieces('<tg-emoji emoji-id="x">📉</tg-emoji> y'), ["📉 y"])


class SendTests(unittest.IsolatedAsyncioTestCase):
    def _refused(self) -> TelegramBadRequest:
        return TelegramBadRequest(method=MagicMock(), message="rich messages are not supported")

    async def test_rich_alert_is_sent_once_with_the_buttons(self):
        bot = AsyncMock()
        bot.send_rich_message.return_value = "sent"
        result = await send_usage_alert(bot, 1001, {}, ALERT_TRAFFIC, _facts(), now=NOW, extras=AlertExtras())
        self.assertEqual(result, "sent")
        kwargs = bot.send_rich_message.await_args.kwargs
        self.assertEqual(kwargs["chat_id"], 1001)
        self.assertIsNotNone(kwargs["reply_markup"])
        bot.send_message.assert_not_awaited()

    async def test_refused_rich_alert_falls_back_to_the_html_alert(self):
        bot = AsyncMock()
        bot.send_rich_message.side_effect = self._refused()
        bot.send_message.return_value = "text"
        result = await send_usage_alert(bot, 1001, {}, ALERT_TIME, _facts(), now=NOW, extras=AlertExtras())
        self.assertEqual(result, "text")
        self.assertIn("⏰", bot.send_message.await_args.args[1])
        self.assertEqual(bot.send_message.await_args.kwargs["parse_mode"], "HTML")

    async def test_unknown_outcome_is_not_sent_again_as_text(self):
        bot = AsyncMock()
        bot.send_rich_message.side_effect = TelegramNetworkError(method=MagicMock(), message="timeout")
        with self.assertRaises(TelegramNetworkError):
            await send_usage_alert(bot, 1001, {}, ALERT_TRAFFIC, _facts(), now=NOW, extras=AlertExtras())
        bot.send_message.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
