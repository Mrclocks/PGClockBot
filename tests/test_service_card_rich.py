"""The customer's service card is shown as a Telegram rich message, with the text card as fallback."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.methods import EditMessageText
from aiogram.types import InputRichMessage

from app.bot.tg_utils import safe_edit_text
from app.services.formatting import format_bytes
from app.services.numbers import to_fa_digits as fa
from app.services.service_card_rich import build_service_card_rich

GIB = 1024**3
TITLE = "📦 سرویس شما"


def texts(node: Any) -> list[str]:
    """Every plain string inside a rich message, in order."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, list):
        return [s for item in node for s in texts(item)]
    if isinstance(node, dict):
        return [s for key, value in node.items() if key not in {"type", "align", "valign"} for s in texts(value)]
    return []


def dumped(rich: InputRichMessage | None) -> dict[str, Any]:
    assert rich is not None
    return rich.model_dump(mode="json", exclude_none=True)


def rows(rich: InputRichMessage | None) -> dict[str, str]:
    """The card's table as label -> value."""
    (table,) = [b for b in dumped(rich)["blocks"] if b["type"] == "table"]
    return {texts(label)[0]: texts(value)[0] for label, value in table["cells"]}


def active_info(**extra: Any) -> dict[str, Any]:
    expire = datetime.now(timezone.utc) + timedelta(days=22, hours=5, minutes=30)
    return {
        "username": "ali_shop_42",
        "status": "active",
        "used_traffic": 12 * GIB,
        "data_limit": 50 * GIB,
        "expire": expire.isoformat(),
        **extra,
    }


def bad_request(message: str = "Bad Request: rich messages are not supported") -> TelegramBadRequest:
    return TelegramBadRequest(method=MagicMock(), message=message)


class BuildTests(unittest.TestCase):
    def test_limited_service_shows_used_left_total_expiry_and_time_left(self) -> None:
        table = rows(build_service_card_rich(active_info(), ui={}))
        self.assertEqual(table["مصرف‌شده"], fa(format_bytes(12 * GIB)))
        self.assertEqual(table["باقی‌مانده"], fa(format_bytes(38 * GIB)))
        self.assertEqual(table["حجم کل"], fa(format_bytes(50 * GIB)))
        self.assertEqual(table["زمان مانده"], "۲۲ روز و ۵ ساعت")
        self.assertIn("انقضا", table)

    def test_card_is_right_to_left_with_title_and_account_line(self) -> None:
        data = dumped(build_service_card_rich(active_info(), ui={}))
        self.assertTrue(data["is_rtl"])
        self.assertEqual(data["blocks"][0]["type"], "heading")
        self.assertIn(TITLE, texts(data["blocks"][0]))
        self.assertIn("ali_shop_42", texts(data["blocks"][1]))
        self.assertIn("🟢 فعال", texts(data["blocks"][1]))

    def test_unlimited_service_has_no_left_row(self) -> None:
        table = rows(build_service_card_rich(active_info(data_limit=0, expire=None), ui={}))
        self.assertEqual(table["حجم کل"], "نامحدود")
        self.assertNotIn("باقی‌مانده", table)
        self.assertEqual(table["انقضا"], "نامحدود")
        self.assertNotIn("زمان مانده", table)

    def test_expired_service_says_so_instead_of_zero_days(self) -> None:
        past = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        table = rows(build_service_card_rich(active_info(status="expired", expire=past), ui={}))
        self.assertEqual(table["زمان مانده"], "منقضی")

    def test_waiting_service_shows_its_pending_duration(self) -> None:
        info = active_info(status="on_hold", expire=None, on_hold_expire_duration=30 * 86400)
        table = rows(build_service_card_rich(info, ui={}))
        self.assertEqual(table["انقضا"], "۳۰ روز (پس از اتصال)")
        self.assertEqual(table["زمان مانده"], "۳۰ روز")

    def test_unknown_usage_shows_the_saved_total(self) -> None:
        info = {"username": "u", "status": "active", "stored_data_limit": 20 * GIB}
        table = rows(build_service_card_rich(info, ui={}))
        self.assertEqual(table["مصرف‌شده"], "نامشخص")
        self.assertEqual(table["حجم کل"], fa(format_bytes(20 * GIB)))

    def test_last_online_is_folded_and_saved_values_get_a_footer(self) -> None:
        info = active_info(online_at=datetime.now(timezone.utc).isoformat(), stored_at="2026-11-20T10:00:00+00:00")
        kinds = [b["type"] for b in dumped(build_service_card_rich(info, ui={}))["blocks"]]
        self.assertIn("details", kinds)
        self.assertEqual(kinds[-1], "footer")

    def test_a_card_with_a_panel_error_stays_text(self) -> None:
        self.assertIsNone(build_service_card_rich(active_info(error_message="panel down"), ui={}))

    def test_hostile_username_is_plain_text(self) -> None:
        rich = build_service_card_rich(active_info(username="<b>x</b>&amp;"), ui={})
        self.assertIn("<b>x</b>&amp;", texts(dumped(rich)))

    def test_card_validates_as_a_bot_api_edit(self) -> None:
        rich = build_service_card_rich(active_info(online_at="2026-11-28T10:00:00+00:00"), ui={})
        EditMessageText(chat_id=1, message_id=2, rich_message=rich)


class EditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.rich = build_service_card_rich(active_info(), ui={})
        self.message = MagicMock()
        self.message.edit_text = AsyncMock()
        self.message.answer = AsyncMock()

    async def test_rich_edit_replaces_the_message_without_the_text(self) -> None:
        self.assertTrue(await safe_edit_text(self.message, "text card", rich_message=self.rich))
        self.message.edit_text.assert_awaited_once()
        kwargs = self.message.edit_text.await_args.kwargs
        self.assertIs(kwargs["rich_message"], self.rich)
        self.assertIsNone(kwargs["parse_mode"])

    async def test_refused_rich_edit_falls_back_to_the_text_card(self) -> None:
        self.message.edit_text.side_effect = [bad_request(), None]
        self.assertTrue(await safe_edit_text(self.message, "text card", rich_message=self.rich))
        self.assertEqual(self.message.edit_text.await_args.args, ("text card",))
        self.message.answer.assert_not_awaited()

    async def test_unchanged_rich_card_is_not_edited_again_as_text(self) -> None:
        self.message.edit_text.side_effect = bad_request("Bad Request: message is not modified")
        self.assertFalse(await safe_edit_text(self.message, "text card", rich_message=self.rich))
        self.assertEqual(self.message.edit_text.await_count, 1)

    async def test_network_error_retries_the_same_message_as_text(self) -> None:
        self.message.edit_text.side_effect = [TelegramNetworkError(method=MagicMock(), message="timeout"), None]
        self.assertTrue(await safe_edit_text(self.message, "text card", rich_message=self.rich))
        self.assertEqual(self.message.edit_text.await_count, 2)
        self.message.answer.assert_not_awaited()

    async def test_unexpected_rich_error_still_shows_the_text_card(self) -> None:
        self.message.edit_text.side_effect = [RuntimeError("session closed"), None]
        self.assertTrue(await safe_edit_text(self.message, "text card", rich_message=self.rich))
        self.assertEqual(self.message.edit_text.await_args.args, ("text card",))

    async def test_without_a_rich_card_the_text_is_edited_as_before(self) -> None:
        self.assertTrue(await safe_edit_text(self.message, "text card", rich_message=None))
        self.assertEqual(self.message.edit_text.await_args.args, ("text card",))


class ServiceViewTests(unittest.IsolatedAsyncioTestCase):
    async def test_service_view_sends_the_rich_card_with_the_text_fallback(self) -> None:
        from app.bot.handlers.services import svc_view

        callback = AsyncMock()
        callback.data = "svc:view:9"
        svc = MagicMock(
            id=9, bot_user_id=1, pg_username="ali_shop_42", panel_missing_at=None,
            subscription_url="https://sub.example/sub/tok",
        )
        session = AsyncMock()
        session.get = AsyncMock(return_value=svc)
        with (
            patch("app.bot.handlers.services.customer_may_use_service", AsyncMock(return_value=True)),
            patch("app.bot.handlers.services.hold_marks", AsyncMock(return_value={})),
            patch("app.bot.handlers.services.get_all_settings", AsyncMock(return_value={})),
            patch("app.bot.handlers.services.fetch_live_service_info", AsyncMock(return_value=active_info())),
            patch("app.bot.handlers.services.period_view", side_effect=lambda info, _svc: info),
            patch("app.bot.handlers.services.with_stored_quota", side_effect=lambda info, _svc: info),
            patch("app.services.bot_user_admin.sync_service_quota_cache"),
            patch("app.bot.handlers.services.safe_edit_text", new_callable=AsyncMock) as edit,
        ):
            await svc_view(callback, session, MagicMock(id=1))
        text = edit.await_args.args[1]
        rich = edit.await_args.kwargs["rich_message"]
        self.assertIn("ali_shop_42", text)
        self.assertIsInstance(rich, InputRichMessage)
        self.assertIn("ali_shop_42", texts(dumped(rich)))
        self.assertIsNotNone(edit.await_args.kwargs["reply_markup"])


if __name__ == "__main__":
    unittest.main()
