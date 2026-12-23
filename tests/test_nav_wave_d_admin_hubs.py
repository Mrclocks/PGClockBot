"""Wave D: admin / PG / reseller manage hubs as inline (no submenu chrome)."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class AdminHubKeyboardTests(unittest.TestCase):
    def test_home_and_reports_callbacks(self):
        from app.bot.admin_menu import admin_home_keyboard, admin_reports_hub_keyboard

        home = [
            b.callback_data
            for row in admin_home_keyboard({}).inline_keyboard
            for b in row
        ]
        self.assertEqual(
            home,
            [
                "cmd:s",
                "cmd:h",
                "dep:n",
                "nv:adm:users",
                "nv:adm:resellers",
                "nv:adm:plans",
                "nv:adm:marketing",
                "nv:adm:broadcast",
                "nv:adm:support",
                "nv:adm:reports",
                "nv:adm:settings",
                "nv:adm:pg",
                "menu:home",
            ],
        )
        reports = [
            b.callback_data
            for row in admin_reports_hub_keyboard({}).inline_keyboard
            for b in row
        ]
        self.assertIn("adm:dash", reports)
        self.assertIn("adm:reports:week", reports)
        self.assertIn("nv:adm:home", reports)
        self.assertNotIn("nv:adm:close", reports)

    def test_pg_reuses_adm_pg_prefix(self):
        from app.bot.pg_hub import PgHubAccess, pg_hub_keyboard

        feats = frozenset(
            {
                "pg_overview",
                "pg_users",
                "pg_nodes",
                "pg_groups",
                "pg_templates",
            }
        )
        data = [
            b.callback_data
            for row in pg_hub_keyboard(
                {}, PgHubAccess(feats, True, True)
            ).inline_keyboard
            for b in row
        ]
        self.assertTrue(all(d.startswith(("adm:pg:", "nv:adm:")) for d in data))
        self.assertIn("adm:pg:stats", data)
        self.assertIn("nv:adm:home", data)

    def test_loyalty_manage_callbacks(self):
        from app.bot.nav_inline import admin_loyalty_manage_hub_keyboard

        data = [
            b.callback_data
            for row in admin_loyalty_manage_hub_keyboard({}).inline_keyboard
            for b in row
        ]
        self.assertIn("nv:adm:loy:overview", data)
        self.assertIn("nv:adm:loy:tiers", data)
        self.assertIn("nv:adm:marketing", data)

    def test_reseller_manage_uses_ra_prefix(self):
        from app.bot.nav_inline import reseller_manage_hub_keyboard

        profile = MagicMock()
        with patch(
            "app.bot.reply_keyboards._reseller_submenu_entries",
            return_value=[("res_dash", "خانه"), ("res_plans", "پلن")],
        ):
            data = [
                b.callback_data
                for row in reseller_manage_hub_keyboard(
                    profile, {}
                ).inline_keyboard
                for b in row
            ]
        self.assertEqual(
            data, ["cmd:s", "cmd:h", "nv:res:grp:sales", "nv:res:grp:reports", "nv:res:grp:account", "menu:home"]
        )


class OpenAdminHomeInlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_inline_one_message_home(self):
        from app.bot.handlers.reply_nav import open_admin_home

        message = AsyncMock()
        message.answer = AsyncMock(return_value=MagicMock())
        session = AsyncMock()
        db_user = MagicMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        state.update_data = AsyncMock()

        with (
            patch(
                "app.bot.handlers.reply_nav._deny_unless_owner",
                AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.reply_nav.get_all_settings",
                AsyncMock(return_value={"nav_mode": "inline"}),
            ),
            patch(
                "app.services.admin_home_summary.admin_home_lines",
                AsyncMock(return_value=[]),
            ),
            patch(
                "app.services.admin_counters.pending_counts",
                AsyncMock(return_value=MagicMock(payments=0, tickets=0, cancellations=0, total=0)),
            ),
            patch(
                "app.bot.handlers.reply_nav.nav.show_nav_keyboard",
                new_callable=AsyncMock,
            ) as show_nav,
        ):
            await open_admin_home(message, session, db_user, state)

        message.answer.assert_awaited()
        self.assertEqual(message.answer.await_count, 1)
        markup = message.answer.await_args.kwargs.get("reply_markup")
        self.assertTrue(hasattr(markup, "inline_keyboard"))
        data = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn("nv:adm:reports", data)
        show_nav.assert_not_awaited()

    async def test_stale_classic_still_inline_home(self):
        """Option B: the admin home stays inline even if nav_mode=classic lingers."""
        from app.bot.handlers.reply_nav import open_admin_home

        message = AsyncMock()
        message.answer = AsyncMock(return_value=MagicMock())
        session = AsyncMock()
        db_user = MagicMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        state.update_data = AsyncMock()

        with (
            patch(
                "app.bot.handlers.reply_nav._deny_unless_owner",
                AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.reply_nav.get_all_settings",
                AsyncMock(return_value={"nav_mode": "classic"}),
            ),
            patch(
                "app.services.admin_home_summary.admin_home_lines",
                AsyncMock(return_value=[]),
            ),
            patch(
                "app.services.admin_counters.pending_counts",
                AsyncMock(return_value=MagicMock(payments=0, tickets=0, cancellations=0, total=0)),
            ),
            patch(
                "app.bot.handlers.reply_nav.nav.show_nav_keyboard",
                new_callable=AsyncMock,
            ) as show_nav,
        ):
            await open_admin_home(message, session, db_user, state)

        message.answer.assert_awaited()
        markup = message.answer.await_args.kwargs.get("reply_markup")
        self.assertTrue(hasattr(markup, "inline_keyboard"))
        show_nav.assert_not_awaited()


class OpenPgHomeInlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_inline_pg_hub(self):
        from app.bot.handlers.reply_nav import open_pg_home

        message = AsyncMock()
        message.answer = AsyncMock(return_value=MagicMock())
        session = AsyncMock()
        db_user = MagicMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        state.update_data = AsyncMock()
        feats = frozenset({"pg_overview", "pg_users"})

        with (
            patch(
                "app.bot.auth.bot_may_open_pg_hub",
                AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.auth.is_bot_owner_principal",
                AsyncMock(return_value=False),
            ),
            patch(
                "app.bot.auth.bot_migrated_pg_features",
                AsyncMock(return_value=feats),
            ),
            patch(
                "app.bot.auth.bot_pg_can_create_user",
                AsyncMock(return_value=False),
            ),
            patch(
                "app.bot.auth.bot_pg_can_list_users",
                AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.reply_nav.get_all_settings",
                AsyncMock(return_value={"nav_mode": "inline"}),
            ),
            patch(
                "app.bot.handlers.reply_nav.nav.show_nav_keyboard",
                new_callable=AsyncMock,
            ) as show_nav,
        ):
            await open_pg_home(
                message, session, db_user, state, is_reseller_bot=False
            )

        message.answer.assert_awaited()
        markup = message.answer.await_args.kwargs.get("reply_markup")
        data = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertEqual(data, ["adm:pg:stats", "adm:pg:users", "nv:adm:home"])
        show_nav.assert_not_awaited()


class ShowNavKeyboardAdminInlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_admin_ops_keeps_main_kb(self):
        from app.bot import menu_nav as nav

        message = AsyncMock()
        message.answer = AsyncMock(return_value=MagicMock())
        session = AsyncMock()
        db_user = MagicMock()
        state = AsyncMock()
        state.get_data = AsyncMock(return_value={})
        state.update_data = AsyncMock()
        main_kb = MagicMock(name="MAIN_ADMIN")

        with (
            patch(
                "app.bot.menu_nav.get_all_settings",
                AsyncMock(return_value={"nav_mode": "inline"}),
            ),
            patch(
                "app.bot.menu_nav.build_main_reply_keyboard",
                AsyncMock(return_value=(main_kb, {}, "admin")),
            ),
        ):
            await nav.show_nav_keyboard(
                message,
                session,
                db_user,
                nav.NAV_ADMIN_OPS,
                text="ops",
                state=state,
                is_reseller_bot=False,
                reseller_owner_id=None,
            )

        self.assertIs(
            message.answer.await_args.kwargs.get("reply_markup"),
            main_kb,
        )


class OpenAdminLoyaltyInlineTests(unittest.IsolatedAsyncioTestCase):
    async def test_inline_loyalty_manage_hub(self):
        from app.bot.handlers.loyalty import open_admin_loyalty_hub

        message = AsyncMock()
        message.answer = AsyncMock(return_value=MagicMock())
        session = AsyncMock()
        db_user = MagicMock()
        state = AsyncMock()

        with (
            patch(
                "app.bot.handlers.loyalty.resolve_loyalty_manage_scope",
                AsyncMock(return_value=(None, True)),
            ),
            patch(
                "app.bot.handlers.loyalty.ensure_loyalty_defaults",
                AsyncMock(),
            ),
            patch(
                "app.bot.handlers.loyalty.loyalty_enabled",
                AsyncMock(return_value=True),
            ),
            patch(
                "app.services.users.get_all_settings",
                AsyncMock(return_value={"nav_mode": "inline"}),
            ),
            patch(
                "app.bot.menu_nav.show_nav_keyboard",
                new_callable=AsyncMock,
            ) as show_nav,
        ):
            state.get_data = AsyncMock(return_value={})
            state.update_data = AsyncMock()
            await open_admin_loyalty_hub(message, session, db_user, state)

        message.answer.assert_awaited()
        markup = message.answer.await_args.kwargs.get("reply_markup")
        data = [b.callback_data for row in markup.inline_keyboard for b in row]
        self.assertIn("nv:adm:loy:overview", data)
        show_nav.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
