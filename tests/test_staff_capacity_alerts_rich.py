"""Shop capacity and sold-volume alerts say what is left and go out as rich messages, text where refused."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import InputRichBlockTable

from app.jobs import panel_alert_notifications as job
from app.services import panel_alert_notifications as svc
from app.services.chat_records import is_keeping
from app.services.notifications import _send_to_chats
from app.services.rich_report import build_rich_report
from app.services.volume_allocation import VOLUME_LEFT_LABEL, _threshold_rich, _threshold_text

GB = 1024**3


def _rows(rich) -> dict[str, str]:
    (table,) = [block for block in rich.blocks if isinstance(block, InputRichBlockTable)]
    return {row[0].text: row[1].text.text for row in table.cells}


class CapacityContentTests(unittest.TestCase):
    ADMIN = {"data_limit": 500 * GB, "used_traffic": 490 * GB, "max_users": 100, "total_users": 95}

    def test_capacity_left_per_limited_meter(self):
        self.assertEqual(svc.capacity_left(self.ADMIN), svc.CapacityLeft(traffic=10 * GB, users=5))
        self.assertEqual(svc.capacity_left({"max_users": 10, "total_users": 12}), svc.CapacityLeft(users=0))
        self.assertEqual(svc.capacity_left(None), svc.CapacityLeft())

    def test_capacity_alert_says_what_is_left_not_a_share_of_the_limit(self):
        signal = svc.capacity_signal(5, svc.capacity_percent(self.ADMIN), 80.0, left=svc.capacity_left(self.ADMIN))
        self.assertEqual(signal.count, 1)
        self.assertIn("<b>۱۰ گیگ</b>", signal.text)
        self.assertIn("<b>۵</b>", signal.text)
        self.assertNotIn("از سقف", signal.text)
        rows = _rows(signal.rich)
        self.assertEqual(rows[svc.TRAFFIC_LEFT_LABEL], "۱۰ گیگ")
        self.assertEqual(rows[svc.USERS_LEFT_LABEL], "۵")

    def test_an_unlimited_meter_is_left_out(self):
        admin = {"max_users": 10, "total_users": 9}
        signal = svc.capacity_signal(5, svc.capacity_percent(admin), 80.0, left=svc.capacity_left(admin))
        self.assertEqual(list(_rows(signal.rich)), [svc.USERS_LEFT_LABEL])
        self.assertNotIn(svc.TRAFFIC_LEFT_LABEL, signal.text)

    def test_signals_still_compare_without_their_rich_message(self):
        left = svc.capacity_left(self.ADMIN)
        self.assertEqual(svc.capacity_signal(5, 90.0, 80.0, left=left), svc.capacity_signal(5, 90.0, 80.0, left=left))

    def test_sold_volume_alert_says_what_is_left_to_sell(self):
        text = _threshold_text(1, 85 * GB, 100 * GB)
        self.assertIn("<b>۱۵ گیگ</b>", text)
        self.assertNotIn("85", text)
        self.assertEqual(_rows(_threshold_rich(1, 85 * GB, 100 * GB))[VOLUME_LEFT_LABEL], "۱۵ گیگ")
        self.assertEqual(_rows(_threshold_rich(2, 120 * GB, 100 * GB))[VOLUME_LEFT_LABEL], "۰ بایت")


class RichFanOutTests(unittest.IsolatedAsyncioTestCase):
    RICH = build_rich_report("عنوان", [])

    async def test_rich_message_goes_out_and_text_does_not(self):
        bot = AsyncMock()
        sent: list = []
        count = await _send_to_chats(bot, [1, 2], "text", rich=self.RICH, sent_messages=sent)
        self.assertEqual(count, 2)
        self.assertEqual(bot.send_rich_message.await_count, 2)
        bot.send_message.assert_not_awaited()
        self.assertEqual(len(sent), 2)

    async def test_a_chat_that_refuses_rich_gets_the_text(self):
        bot = AsyncMock()
        bot.send_rich_message.side_effect = TelegramBadRequest(method=MagicMock(), message="unsupported")
        count = await _send_to_chats(bot, [1], "text", rich=self.RICH)
        self.assertEqual(count, 1)
        self.assertEqual(bot.send_message.await_args.args[1], "text")

    async def test_an_unknown_outcome_is_not_sent_again_as_text(self):
        bot = AsyncMock()
        bot.send_rich_message.side_effect = TelegramNetworkError(method=MagicMock(), message="timeout")
        self.assertEqual(await _send_to_chats(bot, [1], "text", rich=self.RICH), 0)
        bot.send_message.assert_not_awaited()

    async def test_without_rich_the_text_is_sent_as_before(self):
        bot = AsyncMock()
        await _send_to_chats(bot, [1], "text")
        bot.send_rich_message.assert_not_awaited()
        bot.send_message.assert_awaited_once()

    async def test_staff_notices_are_kept_in_the_chat_rich_or_text(self):
        seen: list[bool] = []

        async def record(*args, **kwargs):
            seen.append(is_keeping())
            return MagicMock()

        bot = AsyncMock()
        bot.send_rich_message.side_effect = record
        bot.send_message.side_effect = record
        await _send_to_chats(bot, [1], "text", rich=self.RICH)
        await _send_to_chats(bot, [2], "text")
        self.assertEqual(seen, [True, True])

    async def test_announce_hands_the_rich_message_to_the_dispatcher(self):
        signal = svc.capacity_signal(5, 90.0, 80.0, left=svc.CapacityLeft(users=1))
        dispatch = AsyncMock(return_value=1)
        session = MagicMock()
        with patch.object(job, "claim_signal", AsyncMock(return_value=True)), \
                patch.object(job, "_dispatch_dual_notify", dispatch), patch.object(job, "SEND_PAUSE_SECONDS", 0), \
                patch.object(job, "_markup", AsyncMock(return_value=None)):
            await job.announce(MagicMock(), session, signal)
        self.assertIs(dispatch.await_args.kwargs["rich"], signal.rich)


if __name__ == "__main__":
    unittest.main()
