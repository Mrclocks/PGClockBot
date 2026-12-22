"""Pure-inline staff nav: thin reply KB + one edited panel (v0.2.43)."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch


class AdminMainReplyInlineTests(unittest.TestCase):
    def test_inline_admin_uses_user_menu_plus_panel_entry(self):
        import app.bot.keyboards  # noqa: F401
        from app.bot.reply_keyboards import main_reply_keyboard
        from app.db.models import Role

        ui = {
            "nav_mode": "inline",
            "menu_layout": "compact",
            "menu_order": "shop,wallet,support",
            "btn_shop": "خرید",
            "btn_wallet": "کیف",
            "btn_support": "پشتیبانی",
            "btn_admin": "🛠 پنل ادمین",
            "loyalty_enabled": "0",
        }
        labels = [
            b.text
            for row in main_reply_keyboard(
                Role.ADMIN.value, has_services=False, ui=ui
            ).keyboard
            for b in row
        ]
        self.assertIn("🛠 پنل ادمین", labels)
        self.assertIn("خرید", labels)
        self.assertNotIn("🗓 عملیات روزانه", labels)
        self.assertNotIn("🛠 سیستم", labels)

    def test_stale_classic_admin_still_thin_not_four_groups(self):
        """Option B: admin reply KB stays thin even if nav_mode=classic lingers."""
        import app.bot.keyboards  # noqa: F401
        from app.bot.reply_keyboards import main_reply_keyboard
        from app.db.models import Role

        ui = {
            "nav_mode": "classic",
            "menu_layout": "compact",
            "menu_order": "shop,wallet",
            "btn_shop": "خرید",
            "btn_wallet": "کیف",
            "btn_admin": "🛠 پنل ادمین",
            "btn_menu_home": "🏠 منوی اصلی",
        }
        labels = [
            b.text
            for row in main_reply_keyboard(
                Role.ADMIN.value, has_services=False, ui=ui
            ).keyboard
            for b in row
        ]
        self.assertIn("🛠 پنل ادمین", labels)
        self.assertIn("خرید", labels)
        self.assertNotIn("🗓 عملیات روزانه", labels)
        self.assertNotIn("🛠 سیستم", labels)


class ResellerThinReplyTests(unittest.TestCase):
    def test_inline_reseller_hub_is_thin(self):
        import app.bot.keyboards  # noqa: F401
        from app.bot.reply_keyboards import reseller_hub_main_keyboard

        labels = [
            b.text
            for row in reseller_hub_main_keyboard(
                None, {"nav_mode": "inline", "show_restart_button": "0"}
            ).keyboard
            for b in row
        ]
        # Defaults from btn_reseller + btn_adm_preview (settings keys)
        self.assertEqual(
            labels,
            ["🤝 پنل نماینده", "👁 پیش‌نمایش منوی کاربر"],
        )


class GroupHubBackHomeTests(unittest.TestCase):
    def test_group_backs_go_to_admin_home(self):
        from app.bot.admin_menu import admin_reports_hub_keyboard
        from app.bot.nav_inline import (
            admin_broadcast_hub_keyboard,
            admin_marketing_hub_keyboard,
            admin_plans_audience_hub_keyboard,
            admin_resellers_hub_keyboard,
            admin_settings_hub_keyboard,
            admin_users_hub_keyboard,
        )
        from app.bot.pg_hub import PgHubAccess, pg_hub_keyboard

        for kb_fn in (
            admin_users_hub_keyboard,
            admin_resellers_hub_keyboard,
            admin_plans_audience_hub_keyboard,
            admin_marketing_hub_keyboard,
            admin_broadcast_hub_keyboard,
            admin_reports_hub_keyboard,
            lambda ui: pg_hub_keyboard(ui, PgHubAccess(frozenset({"pg_users"}))),
            admin_settings_hub_keyboard,
        ):
            data = [
                b.callback_data for row in kb_fn({}).inline_keyboard for b in row
            ]
            self.assertIn("nv:adm:home", data)
            self.assertNotIn("nv:adm:close", data)


class OpenAdminHomePanelTests(unittest.IsolatedAsyncioTestCase):
    async def test_inline_home_presents_groups_panel(self):
        from app.bot.handlers.reply_nav import open_admin_home

        message = AsyncMock()
        message.from_user = MagicMock(is_bot=False)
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
                "app.bot.handlers.reply_nav.nav.set_nav_level",
                new_callable=AsyncMock,
            ),
            patch(
                "app.bot.nav_inline.present_nav_panel",
                new_callable=AsyncMock,
            ) as present,
            patch(
                "app.bot.admin_menu.admin_home_keyboard",
                return_value="GROUPS",
            ),
            patch(
                "app.services.admin_home_summary.admin_home_lines",
                AsyncMock(return_value=[]),
            ),
            patch(
                "app.services.admin_counters.pending_counts",
                AsyncMock(
                    return_value=MagicMock(
                        payments=0, tickets=0, cancellations=0, total=0
                    )
                ),
            ),
        ):
            await open_admin_home(message, session, db_user, state)

        present.assert_awaited()
        self.assertEqual(present.await_args.kwargs.get("inline"), "GROUPS")


class LastingStaffReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_inline_returns_main_not_classic(self):
        from app.bot.nav_chrome import lasting_staff_reply

        session = AsyncMock()
        db_user = MagicMock()
        main_kb = MagicMock(name="MAIN")
        classic = MagicMock(name="CLASSIC")

        with (
            patch(
                "app.bot.nav_chrome.get_all_settings",
                AsyncMock(return_value={"nav_mode": "inline"}),
            ),
            patch(
                "app.bot.menu_nav.build_main_reply_keyboard",
                AsyncMock(return_value=(main_kb, {}, "admin")),
            ),
        ):
            out = await lasting_staff_reply(session, db_user, classic=classic, is_reseller_bot=False, reseller_owner_id=None)

        self.assertIs(out, main_kb)

    async def test_classic_arg_ignored_always_main(self):
        """``classic`` submenu arg is ignored — Option B always heals to main KB."""
        from app.bot.nav_chrome import lasting_staff_reply

        session = AsyncMock()
        db_user = MagicMock()
        main_kb = MagicMock(name="MAIN")
        classic = MagicMock(name="CLASSIC")

        with (
            patch(
                "app.bot.nav_chrome.get_all_settings",
                AsyncMock(return_value={"nav_mode": "classic"}),
            ),
            patch(
                "app.bot.menu_nav.build_main_reply_keyboard",
                AsyncMock(return_value=(main_kb, {}, "admin")),
            ),
        ):
            out = await lasting_staff_reply(session, db_user, classic=classic, is_reseller_bot=False, reseller_owner_id=None)

        self.assertIs(out, main_kb)
        self.assertIsNot(out, classic)


class AnswerStaffNavReopenTests(unittest.IsolatedAsyncioTestCase):
    async def test_cancel_reopens_panel_silently_without_لغو_شد_heal(self):
        """Option B: «لغو شد.» + reopen_panel must not send a heal bubble."""
        from app.bot.nav_chrome import answer_staff_nav

        message = AsyncMock()
        message.answer = AsyncMock()
        session = AsyncMock()
        db_user = MagicMock()
        state = AsyncMock()
        reopen = AsyncMock()

        with (
            patch(
                "app.bot.nav_chrome.get_all_settings",
                AsyncMock(return_value={"nav_mode": "inline"}),
            ),
            patch(
                "app.bot.nav_chrome.heal_main_reply",
                new_callable=AsyncMock,
            ) as heal,
            patch(
                "app.bot.nav_inline.is_bot_panel_message",
                return_value=True,
            ),
        ):
            await answer_staff_nav(
                message,
                session,
                db_user,
                text="لغو شد.",
                classic=MagicMock(),
                state=state,
                reopen_panel=reopen,
                clear_state=True,
                is_reseller_bot=False,
                reseller_owner_id=None,
            )

        heal.assert_not_awaited()
        message.answer.assert_not_awaited()
        state.clear.assert_awaited()
        reopen.assert_awaited()

    async def test_non_cancel_text_still_heals_when_reopening(self):
        from app.bot.nav_chrome import answer_staff_nav

        message = AsyncMock()
        message.answer = AsyncMock()
        session = AsyncMock()
        db_user = MagicMock()
        state = AsyncMock()
        main_kb = MagicMock(name="MAIN")
        reopen = AsyncMock()

        with (
            patch(
                "app.bot.nav_chrome.get_all_settings",
                AsyncMock(return_value={"nav_mode": "inline"}),
            ),
            patch(
                "app.bot.menu_nav.build_main_reply_keyboard",
                AsyncMock(return_value=(main_kb, {}, "admin")),
            ),
            patch(
                "app.bot.nav_inline.is_bot_panel_message",
                return_value=False,
            ),
        ):
            await answer_staff_nav(
                message,
                session,
                db_user,
                text="کیبورد اصلی بازیابی شد.",
                classic=MagicMock(),
                state=state,
                reopen_panel=reopen,
                clear_state=True,
                is_reseller_bot=False,
                reseller_owner_id=None,
            )

        message.answer.assert_awaited()
        self.assertIs(message.answer.await_args.kwargs.get("reply_markup"), main_kb)
        reopen.assert_awaited()


if __name__ == "__main__":
    unittest.main()
