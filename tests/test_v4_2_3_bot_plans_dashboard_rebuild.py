"""v4.2.3 — bot plans dashboard rebuild: inline list + add on reply keyboard."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class PlansDashboardRebuildTests(unittest.TestCase):
    def test_the_plan_list_keyboard_offers_add_only(self):
        from app.bot.keyboards import (
            REPLY_ACTION_ADM_PLANS_ADD,
            REPLY_ACTION_ADM_PLANS_CATEGORIES,
            REPLY_ACTION_ADM_PLANS_KIND_USERS_FIXED,
        )
        from app.bot.reply_keyboards import _admin_plans_list_entries

        entries = dict(_admin_plans_list_entries())
        self.assertEqual(entries[REPLY_ACTION_ADM_PLANS_ADD], "➕ افزودن پلن")
        # Category labels open from the plans hub, which both audiences share.
        self.assertNotIn(REPLY_ACTION_ADM_PLANS_CATEGORIES, entries)
        self.assertNotIn(REPLY_ACTION_ADM_PLANS_KIND_USERS_FIXED, entries)

class PlansAddFlowNavTests(unittest.IsolatedAsyncioTestCase):
    async def test_reply_nav_wires_add_flow(self):
        from app.bot import keyboards as kb
        from app.bot import menu_nav as nav
        from app.bot.handlers import reply_nav

        state = AsyncMock()
        state.get_data = AsyncMock(return_value={"_adm_plans_aud": "resellers"})
        with (
            patch.object(reply_nav, "_deny_unless_owner", AsyncMock(return_value=True)),
            patch.object(reply_nav, "get_all_settings", AsyncMock(return_value={})),
            patch.object(nav, "set_nav_level", AsyncMock()) as set_level,
            patch(
                "app.bot.nav_inline.present_nav_panel", AsyncMock()
            ) as present,
        ):
            await reply_nav.dispatch_admin_inline_reply_action(
                AsyncMock(),
                AsyncMock(),
                MagicMock(),
                state,
                kb.REPLY_ACTION_ADM_PLANS_ADD,
            )

        set_level.assert_awaited_once_with(
            state, nav.NAV_ADMIN_PLANS_ADD_TYPE, push=True
        )
        callbacks = [
            b.callback_data
            for row in present.await_args.kwargs["inline"].inline_keyboard
            for b in row
        ]
        self.assertTrue(any(c.startswith("nv:adm:ra:") for c in callbacks))

    async def test_nav_level_for_add_type(self):
        """Back from the add-type step returns to the audience's plan panel."""
        from app.bot import menu_nav as nav
        from app.bot.handlers import reply_nav

        state = AsyncMock()
        state.get_data = AsyncMock(return_value={"_adm_plans_aud": "resellers"})
        with (
            patch.object(nav, "get_nav_level", AsyncMock(return_value=nav.NAV_ADMIN_PLANS_ADD_TYPE)),
            patch.object(nav, "pop_nav_level", AsyncMock(return_value=nav.NAV_ADMIN_PLANS_ADD_TYPE)),
            patch.object(reply_nav, "_deny_unless_owner", AsyncMock(return_value=True)),
            patch.object(reply_nav, "present_admin_plans_audience", AsyncMock()) as panel,
        ):
            await reply_nav.handle_back(AsyncMock(), AsyncMock(), MagicMock(), state)

        panel.assert_awaited_once()
        self.assertEqual(panel.await_args.kwargs["audience"], "resellers")


if __name__ == "__main__":
    unittest.main()
