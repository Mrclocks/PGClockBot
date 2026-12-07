"""Club screens in the bot: staff-typed names and descriptions are escaped, numbers show Persian digits."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot.handlers import loyalty
from app.bot.handlers.loyalty import history_body, rewards_lines
from app.services.loyalty import TierInfo

HOSTILE = '<a href="tg://x">x</a>'


class ClubTextSafetyTests(unittest.IsolatedAsyncioTestCase):
    def test_reward_names_and_descriptions_are_escaped_and_numbers_persian(self) -> None:
        reward = SimpleNamespace(name=HOSTILE, description=f"<b>{HOSTILE}</b>", reward_type="discount_percent",
                                 reward_value="15", points_cost=250)
        text = "\n".join(rewards_lines([reward], 1200))
        self.assertNotIn("<a href", text)
        self.assertIn("&lt;a href", text)
        self.assertIn("۱۲۰۰", text)
        self.assertIn("۲۵۰", text)
        self.assertIn("جایزه‌ای", "\n".join(rewards_lines([], 0)))

    def test_history_descriptions_are_escaped(self) -> None:
        rows = [SimpleNamespace(amount=50, description=HOSTILE, tx_type="earn"),
                SimpleNamespace(amount=-20, description=None, tx_type="<spend>")]
        body = history_body(rows, 30)
        self.assertNotIn("<a href", body)
        self.assertIn("+۵۰", body)
        self.assertIn("-۲۰", body)
        self.assertIn("&lt;spend&gt;", body)
        self.assertIn("<b>۳۰</b>", body)

    async def test_the_level_name_on_the_club_home_is_escaped(self) -> None:
        tier = TierInfo(HOSTILE, 0, None, 500, 1000)
        user = SimpleNamespace(id=1)
        session = SimpleNamespace(refresh=AsyncMock())
        with (patch.object(loyalty, "ensure_loyalty_defaults", AsyncMock()),
              patch.object(loyalty, "_points", AsyncMock(return_value=700)),
              patch.object(loyalty, "get_tier_for_points", AsyncMock(return_value=tier)),
              patch.object(loyalty, "referral_stats", AsyncMock(return_value={"qualified": 3, "total": 4})),
              patch.object(loyalty, "month_earned_points", AsyncMock(return_value=90)),
              patch.object(loyalty, "get_all_settings", AsyncMock(return_value={}))):
            text = await loyalty.build_loyalty_text(session, user)
        self.assertNotIn("<a href", text)
        self.assertIn("&lt;a href", text)
        self.assertIn("۷۰۰", text)
        self.assertIn("۵۰۰", text)
