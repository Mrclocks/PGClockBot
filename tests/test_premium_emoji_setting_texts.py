"""Premium (custom) emoji survive in every editable bot text, not only the message bodies.

Alerts, service notices, connection-status texts, payment guides and delivery titles used to
drop premium emoji on save in the bot, or leak the packed storage form into the message.
"""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from aiogram.types import MessageEntity

from app.bot.bbc_checkout_view import checkout_text
from app.bot.connection_status_ui import monitor_text
from app.services.bbc_settlement import BbcCheckout
from app.services.customer_action_notices import custom_notice_text
from app.services.delivery import _pending_order_payload, _subscription_success_outbound
from app.services.rich_text import (
    append_rich_setting,
    is_message_rich_key,
    pack_rich_text,
    pack_setting_from_message,
    rich_setting_html,
    utf16_len,
)
from app.services.usage_alert_messages import time_alert_text, traffic_alert_text

PACK_MARKER = "RICH1"
# Alert and notice templates as a bot edit stores them: premium emoji already as <tg-emoji>.
TIME_TEMPLATE = '<tg-emoji emoji-id="11">⏰</tg-emoji> {service_name} — {shop_title}'
NOTICE_TEMPLATE = '<tg-emoji emoji-id="13">✅</tg-emoji> {service_name} {shop_title}'


def premium(text: str, emoji: str, emoji_id: str) -> str:
    """``text`` packed with one premium emoji on the first ``emoji`` in it."""
    offset = utf16_len(text[: text.index(emoji)])
    entity = MessageEntity(type="custom_emoji", offset=offset, length=utf16_len(emoji), custom_emoji_id=emoji_id)
    return pack_rich_text(text, [entity])


def typed(text: str, emoji: str, emoji_id: str) -> SimpleNamespace:
    """A Telegram message as the editor receives it, with one premium emoji."""
    offset = utf16_len(text[: text.index(emoji)])
    entity = MessageEntity(type="custom_emoji", offset=offset, length=utf16_len(emoji), custom_emoji_id=emoji_id)
    return SimpleNamespace(text=text, entities=[entity])


class SavingInTheBotKeepsPremiumEmojiTests(unittest.TestCase):
    def test_alert_and_notice_templates_store_premium_emoji_as_tg_emoji(self):
        for key in ("user_alert_time_text", "notice_text_service_renew", "notice_text_cleanup_warning"):
            with self.subTest(key=key):
                stored = pack_setting_from_message(key, typed("🔥 متن", "🔥", "77"))
                self.assertEqual(stored, '<tg-emoji emoji-id="77">🔥</tg-emoji> متن')

    def test_status_texts_are_packed_with_their_premium_emoji(self):
        for key in ("connection_status_title", "connection_status_error"):
            with self.subTest(key=key):
                self.assertTrue(is_message_rich_key(key))
                stored = pack_setting_from_message(key, typed("🔥 متن", "🔥", "77"))
                self.assertIn('"custom_emoji_id":"77"', stored)


class RichSettingHtmlTests(unittest.TestCase):
    def test_plain_text_is_returned_as_written(self):
        self.assertEqual(rich_setting_html("<b>{service_name}</b> < 3"), "<b>{service_name}</b> < 3")

    def test_premium_emoji_become_tg_emoji_and_typed_tags_stay(self):
        raw = premium("🔥 <b>{service_name}</b>", "🔥", "77")
        self.assertEqual(rich_setting_html(raw), '<tg-emoji emoji-id="77">🔥</tg-emoji> <b>{service_name}</b>')


class AlertAndNoticeTextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.shop_title = premium("🐸 کلاک", "🐸", "5")

    def test_time_alert_sends_premium_emoji_and_plain_shop_title(self):
        now = datetime.now(timezone.utc)
        ui = {"user_alert_time_text": TIME_TEMPLATE, "shop_title": self.shop_title}
        text = time_alert_text(ui, service_name="svc<1>", expire=now + timedelta(days=2), now=now, renew_button=True)
        self.assertIn('<tg-emoji emoji-id="11">⏰</tg-emoji>', text)
        self.assertIn("svc&lt;1&gt;", text)
        self.assertIn("🐸 کلاک", text)
        self.assertNotIn(PACK_MARKER, text)

    def test_traffic_alert_sends_premium_emoji(self):
        ui = {"user_alert_traffic_text": '<tg-emoji emoji-id="12">📉</tg-emoji> {traffic_used}'}
        text = traffic_alert_text(ui, service_name="svc", used=1.0, limit=2.0)
        self.assertIn('<tg-emoji emoji-id="12">📉</tg-emoji>', text)

    def test_blank_alert_text_still_uses_the_default(self):
        now = datetime.now(timezone.utc)
        text = time_alert_text({}, service_name="svc", expire=now + timedelta(days=1), now=now, renew_button=False)
        self.assertIn("رو به پایان است", text)

    def test_service_notice_sends_premium_emoji_without_leaking_the_packed_title(self):
        ui = {"notice_text_service_renew": NOTICE_TEMPLATE, "shop_title": self.shop_title}
        text = custom_notice_text(ui, "service_renew", service_name="<x>", reason="r")
        self.assertIn('<tg-emoji emoji-id="13">✅</tg-emoji>', text)
        self.assertIn("&lt;x&gt;", text)
        self.assertIn("🐸 کلاک", text)
        self.assertNotIn(PACK_MARKER, text)


class ConnectionStatusTextTests(unittest.TestCase):
    def test_premium_status_title_is_escaped_with_tg_emoji(self):
        ui = {"connection_status_title": premium("📡 وضعیت <سرور>", "📡", "21")}
        self.assertEqual(
            monitor_text(ui, "connection_status_title"),
            '<tg-emoji emoji-id="21">📡</tg-emoji> وضعیت &lt;سرور&gt;',
        )

    def test_plain_status_text_is_still_escaped(self):
        self.assertEqual(monitor_text({"connection_status_empty": "a < b"}, "connection_status_empty"), "a &lt; b")


class PaymentGuideTextTests(unittest.TestCase):
    def test_bbc_guide_with_premium_emoji_does_not_show_the_packed_form(self):
        ui = {"bbc_pay_text": premium("💳 مبلغ {amount} — {shop_title}", "💳", "31"), "shop_title": premium("🐸 کلاک", "🐸", "5")}
        checkout = BbcCheckout(settlement_id=1, payment_url="https://pay.example/x", unique_amount_rial=1_000_010)
        text = checkout_text(ui, checkout, amount_toman=100_000, currency="تومان", order_id=7, payment_id=9)
        self.assertIn('<tg-emoji emoji-id="31">💳</tg-emoji>', text)
        self.assertIn("🐸 کلاک", text)
        self.assertNotIn(PACK_MARKER, text)

    def test_auto_card_hint_keeps_premium_emoji_in_an_html_message(self):
        text, kw = append_rich_setting("<b>کارت</b>", {}, premium("⚡ خودکار", "⚡", "41"))
        self.assertEqual(text, '<b>کارت</b>\n\n<tg-emoji emoji-id="41">⚡</tg-emoji> خودکار')
        self.assertEqual(kw, {})

    def test_auto_card_hint_keeps_premium_emoji_in_an_entity_message(self):
        first = MessageEntity(type="custom_emoji", offset=0, length=2, custom_emoji_id="40")
        hint = premium("  ⚡ خودکار", "⚡", "41")
        text, kw = append_rich_setting("😀 کارت", {"entities": [first], "parse_mode": None}, hint)
        self.assertEqual(text, "😀 کارت\n\n⚡ خودکار")
        added = kw["entities"][-1]
        self.assertEqual(added.custom_emoji_id, "41")
        self.assertEqual(added.offset, utf16_len("😀 کارت\n\n"))
        self.assertIsNone(kw["parse_mode"])

    def test_blank_hint_changes_nothing(self):
        self.assertEqual(append_rich_setting("متن", {}, None), ("متن", {}))


class DeliveryTitleTests(unittest.TestCase):
    def test_premium_delivery_title_is_sent_with_an_html_body(self):
        order = SimpleNamespace(id=5, note="", subscription_url="https://sub.example/x")
        ui = {"delivery_title": premium("🎉 آماده شد", "🎉", "51"), "purchase_success_text": "<b>سفارش {order_id}</b>"}
        text, kw = _subscription_success_outbound(ui, order)
        self.assertEqual(kw, {})
        self.assertIn('<tg-emoji emoji-id="51">🎉</tg-emoji> آماده شد', text)
        self.assertIn("<b>سفارش 5</b>", text)

    def test_premium_payment_ok_title_reaches_the_pending_card(self):
        order = SimpleNamespace(id=5, note="", plan=None)
        ui = {"payment_ok_title": premium("💸 دریافت شد", "💸", "52")}
        payload = _pending_order_payload(ui, None, order, None)
        self.assertIn('<tg-emoji emoji-id="52">💸</tg-emoji> دریافت شد', payload["text"])

    def test_blank_delivery_title_uses_the_default(self):
        order = SimpleNamespace(id=5, note="", subscription_url="")
        text, _kw = _subscription_success_outbound({"purchase_success_text": "ok"}, order)
        self.assertIn("✅ سرویس آماده است", text)


if __name__ == "__main__":
    unittest.main()
