"""Club screens as rich messages: one desk switch, staff-typed names shown as written, the text kept as fallback."""

from __future__ import annotations

import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import InputRichMessage

from app.bot.handlers import admin_settings, loyalty, reseller_settings
from app.bot.handlers.settings_labels import resolve_sub
from app.services.club_rich import club_home_rich, discounts_rich, history_rich, referral_stats_rich, rewards_rich
from app.services.loyalty import REWARD_TYPE_LABELS
from app.services.rich_screens import BOT_FIELDS, CLUB, RICH_SCREEN_DEFAULTS
from app.services.users import keys_for_tab

HOSTILE = '<a href="tg://x">x</a>'
OFF = {CLUB: "0"}


def dumped(rich: InputRichMessage) -> dict[str, Any]:
    return json.loads(rich.model_dump_json(exclude_none=True))


def texts(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, list):
        return [s for item in node for s in texts(item)]
    if isinstance(node, dict):
        return [s for key, value in node.items() if key not in {"type", "align", "valign"} for s in texts(value)]
    return []


def reward(**extra: Any) -> SimpleNamespace:
    return SimpleNamespace(**{"id": 3, "name": HOSTILE, "description": "  یک ماه  ", "reward_type": "discount_percent",
                              "reward_value": "15", "points_cost": 250, **extra})


class ClubRichBuilderTests(unittest.TestCase):
    def test_home_shows_the_numbers_in_persian_and_the_level_as_written(self) -> None:
        found = texts(dumped(club_home_rich("🎖 باشگاه", points=1200, tier=HOSTILE, to_next=300, invites=4,
                                            month_points=90)))
        self.assertIn("🎖 باشگاه", found)
        for value in ("۱۲۰۰", "۳۰۰ امتیاز", "۴", "۹۰", HOSTILE):
            self.assertIn(value, found)
        last_level = texts(dumped(club_home_rich("t", points=0, tier="طلایی", to_next=None, invites=0, month_points=0)))
        self.assertNotIn("📈 تا سطح بعد", last_level)

    def test_rewards_table_keeps_names_and_descriptions_as_plain_text(self) -> None:
        found = texts(dumped(rewards_rich([reward()], 1200, REWARD_TYPE_LABELS)))
        self.assertIn(HOSTILE, found)
        self.assertIn(f"{HOSTILE}: یک ماه", found)
        self.assertIn("۲۵۰", found)
        empty = texts(dumped(rewards_rich([], 0, REWARD_TYPE_LABELS)))
        self.assertIn("هنوز جایزه‌ای تعریف نشده است.", empty)

    def test_discount_code_is_tap_to_copy_and_keeps_its_latin_digits(self) -> None:
        entitlement = SimpleNamespace(percent=15, code="CLUB-AB12", min_purchase_toman=0, max_discount_toman=None,
                                      expires_at=datetime(2026, 12, 20, tzinfo=timezone.utc))
        rich = json.dumps(dumped(discounts_rich([entitlement], "تومان")), ensure_ascii=False)
        self.assertIn('{"type": "code", "text": "CLUB-AB12"}', rich)
        self.assertIn("۱۵٪ تخفیف", rich)
        self.assertIn("بدون سقف", rich)
        self.assertIn("تخفیف فعالی ندارید", json.dumps(dumped(discounts_rich([], "تومان")), ensure_ascii=False))

    def test_history_lists_date_change_and_description(self) -> None:
        rows = [SimpleNamespace(amount=50, description=HOSTILE, tx_type="earn",
                                created_at=datetime(2026, 12, 1, 8, tzinfo=timezone.utc)),
                SimpleNamespace(amount=-20, description=None, tx_type="spend", created_at=None)]
        found = texts(dumped(history_rich(rows, 30)))
        for value in ("+۵۰", "-۲۰", HOSTILE, "spend", "۳۰"):
            self.assertIn(value, found)
        self.assertIn("تاریخچه‌ای نیست.", texts(dumped(history_rich([], 0))))

    def test_referral_stats(self) -> None:
        found = texts(dumped(referral_stats_rich({"total": 7, "qualified": 5, "earned_points": 400})))
        for value in ("۷", "۵", "۴۰۰"):
            self.assertIn(value, found)


def _callback(data: str) -> SimpleNamespace:
    return SimpleNamespace(data=data, answer=AsyncMock(), message=MagicMock())


class ClubRichHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def press(self, handler, data: str, ui: dict, **patches: Any) -> AsyncMock:
        edit = AsyncMock()
        session = SimpleNamespace(refresh=AsyncMock())
        with patch.object(loyalty, "get_all_settings", AsyncMock(return_value=ui)), \
             patch.object(loyalty, "safe_edit_text", edit), \
             patch.object(loyalty, "_points", AsyncMock(return_value=1200)), \
             patch.multiple(loyalty, **patches):
            await handler(_callback(data), session, SimpleNamespace(id=1))
        return edit

    async def test_each_club_screen_sends_rich_with_its_text_and_none_when_switched_off(self) -> None:
        screens = [
            (loyalty.loyalty_rewards, "loy:rewards", {"list_active_rewards": AsyncMock(return_value=[reward()])}),
            (loyalty.loyalty_discounts, "loy:discounts", {"list_available_discounts": AsyncMock(return_value=[])}),
            (loyalty.loyalty_history, "loy:hist:0", {"list_points_history": AsyncMock(return_value=[])}),
            (loyalty.referral_stats_cb, "ref:stats",
             {"referral_stats": AsyncMock(return_value={"total": 1, "qualified": 1, "earned_points": 10})}),
        ]
        for handler, data, patches in screens:
            with self.subTest(screen=data):
                edit = await self.press(handler, data, {}, **patches)
                self.assertIsInstance(edit.await_args.kwargs["rich_message"], InputRichMessage)
                self.assertTrue(edit.await_args.args[1].strip(), "the text stays as the fallback")
                edit = await self.press(handler, data, OFF, **patches)
                self.assertIsNone(edit.await_args.kwargs["rich_message"])

    async def test_rewards_text_fallback_stays_escaped_while_rich_shows_the_name(self) -> None:
        edit = await self.press(loyalty.loyalty_rewards, "loy:rewards", {},
                                list_active_rewards=AsyncMock(return_value=[reward()]))
        self.assertNotIn("<a href", edit.await_args.args[1])
        self.assertIn(HOSTILE, texts(dumped(edit.await_args.kwargs["rich_message"])))

    async def test_switched_off_home_builds_only_the_text(self) -> None:
        summary = AsyncMock()
        with patch.object(loyalty, "club_summary", summary), \
             patch.object(loyalty, "build_loyalty_text", AsyncMock(return_value="points")):
            text, rich = await loyalty.club_home_screen(SimpleNamespace(), SimpleNamespace(id=1), OFF)
        self.assertEqual((text, rich), ("points", None))
        summary.assert_not_awaited()

    async def test_home_loads_the_summary_once_for_text_and_rich(self) -> None:
        data = loyalty.ClubSummary(points=700, tier=HOSTILE, to_next=None, invites=2, month_points=40)
        summary = AsyncMock(return_value=data)
        with patch.object(loyalty, "club_summary", summary), \
             patch.object(loyalty, "get_all_settings", AsyncMock(return_value={})):
            text, rich = await loyalty.club_home_screen(SimpleNamespace(), SimpleNamespace(id=1), {})
        summary.assert_awaited_once()
        self.assertIn("&lt;a href", text)
        self.assertIn(HOSTILE, texts(dumped(rich)))


class ClubSwitchPlacementTests(unittest.TestCase):
    def test_one_switch_on_by_default_in_the_web_tab_and_both_bot_settings(self) -> None:
        self.assertEqual(RICH_SCREEN_DEFAULTS[CLUB], "1")
        self.assertIn(CLUB, keys_for_tab("messages"))
        self.assertIn(CLUB, [field[0] for field in BOT_FIELDS])
        for sections in (admin_settings.SECTIONS, reseller_settings.SECTIONS):
            _, sub = resolve_sub(sections, "shop", "rich")
            self.assertIn(CLUB, [field[0] for field in sub[2]])


class ClubRichReplyPathTests(unittest.IsolatedAsyncioTestCase):
    async def test_rewards_opened_from_the_club_keyboard_send_the_rich_panel(self) -> None:
        message = MagicMock()
        message.from_user = SimpleNamespace(is_bot=False)
        message.answer_rich = AsyncMock()
        message.answer = AsyncMock()
        with patch.object(loyalty, "get_all_settings", AsyncMock(return_value={})), \
             patch.object(loyalty, "_points", AsyncMock(return_value=10)), \
             patch.object(loyalty, "list_active_rewards", AsyncMock(return_value=[reward()])), \
             patch("app.bot.nav_inline._show_as_the_panel", AsyncMock()):
            await loyalty.open_loyalty_rewards_message(message, SimpleNamespace(refresh=AsyncMock()), SimpleNamespace(id=1))
        rich = message.answer_rich.await_args.kwargs["rich_message"]
        self.assertIn(HOSTILE, texts(dumped(rich)))
        message.answer.assert_not_awaited()
