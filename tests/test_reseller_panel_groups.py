"""Shop panel in six groups and two direct entries: entries keep their buttons, every screen backs up to its group."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import reseller, reseller_hub, reseller_reps
from app.bot.handlers.sub_representatives_bot import list_markup
from app.bot.list_pages import page_of
from app.bot.nav_inline import reseller_group_hub_keyboard, reseller_manage_hub_keyboard
from app.bot.reply_keyboards import _reseller_submenu_entries
from app.bot.reseller_hub_groups import (
    NESTED_ACTIONS,
    RESELLER_GROUPS,
    RESELLER_HOME_ACTIONS,
    RESELLER_HOME_LAYOUT,
    back_callback_for,
)
from app.bot.sub_representative_entries import PANEL_CALLBACK
from app.services import bot_feedback_texts as feedback
from app.services.admin_counters import PendingCounts
from tests.test_bot_ui_keyboard_snapshots import sample_reseller_profile

ENTRIES = [
    ("res_dash", "📊 داشبورد"),
    ("res_users", "👥 مشتریان من"),
    ("res_plans", "💎 پلن‌های فروش"),
    ("res_payments", "🧾 رسیدها"),
]


def _callbacks(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row if b.callback_data]


class PanelLayoutTests(unittest.TestCase):
    def test_the_home_lists_only_groups_that_have_an_entry(self) -> None:
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=ENTRIES):
            markup = reseller_manage_hub_keyboard(MagicMock(), {})
        # Reports always hold the staff audit and the account its quick links; the rest need a permitted entry.
        self.assertEqual(
            _callbacks(markup),
            [
                "cmd:s", "cmd:h", "nv:res:grp:customers", "nv:res:grp:sales",
                "nv:res:grp:reports", "nv:res:grp:account", "menu:home",
            ],
        )

    def test_a_shop_with_every_entry_sees_the_doors_in_the_designed_order(self) -> None:
        from app.bot.handlers.shop_broadcast import CB_HUB

        entries = [(action, action) for group in RESELLER_GROUPS for action in group.actions]
        entries += [(action, action) for action in RESELLER_HOME_ACTIONS]
        with (
            patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=entries),
            patch("app.bot.nav_inline.has_bot_perm", return_value=True),
        ):
            rows = reseller_manage_hub_keyboard(MagicMock(), {}).inline_keyboard
        self.assertEqual(
            [[b.callback_data for b in row] for row in rows],
            [
                ["cmd:s", "cmd:h"],
                ["nv:res:grp:customers", "nv:res:ra:res_tickets"],
                [PANEL_CALLBACK, "nv:res:grp:sales"],
                ["nv:res:grp:rewards", CB_HUB],
                ["nv:res:grp:reports", "nv:res:grp:account"],
                ["inb:l", "nv:res:ra:res_settings"],
                ["menu:home"],
            ],
        )
        self.assertEqual(len(RESELLER_HOME_LAYOUT), 10)

    def test_the_action_center_door_needs_the_dashboard_permission(self) -> None:
        for allowed in (True, False):
            with self.subTest(allowed=allowed), patch("app.bot.nav_inline.has_bot_perm", return_value=allowed):
                home = _callbacks(reseller_manage_hub_keyboard(MagicMock(), {}))
                self.assertEqual("inb:l" in home, allowed)

    def test_group_messages_and_shop_settings_open_from_the_home_and_return_there(self) -> None:
        from app.bot.handlers.shop_broadcast import CB_HUB

        entries = [*ENTRIES, ("res_broadcast", "📢 پیام گروهی"), ("res_settings", "⚙️ تنظیمات فروشگاه")]
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=entries):
            home = _callbacks(reseller_manage_hub_keyboard(MagicMock(), {}))
            groups = [_callbacks(reseller_group_hub_keyboard(group.id, MagicMock(), {})) for group in RESELLER_GROUPS]
        self.assertIn(CB_HUB, home)
        self.assertIn("nv:res:ra:res_settings", home)
        for shown in groups:
            self.assertNotIn(CB_HUB, shown)
            self.assertNotIn("nv:res:ra:res_settings", shown)
        self.assertEqual(back_callback_for("res_broadcast"), "nv:res:home")
        self.assertEqual(back_callback_for("res_settings"), "nv:res:home")

    def test_the_queue_counts_sit_on_the_door_that_holds_the_work(self) -> None:
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=[*ENTRIES, ("res_tickets", "🎫")]):
            home = reseller_manage_hub_keyboard(
                MagicMock(), {}, pending_payments=2, pending_tickets=3, pending_deliveries=1
            )
        doors = {b.callback_data: b.text for row in home.inline_keyboard for b in row}
        # Customer tickets are their own door on the home, beside the customers group.
        self.assertTrue(doors["nv:res:ra:res_tickets"].endswith("(۳)"))
        self.assertNotIn("(", doors["nv:res:grp:customers"])
        self.assertTrue(doors["nv:res:grp:sales"].endswith("(۳)"))
        self.assertEqual(back_callback_for("res_tickets"), "nv:res:home")
        self.assertNotIn("(", doors["nv:res:grp:reports"])

    def test_campaigns_open_from_the_group_message_hub_and_return_there(self) -> None:
        from app.bot.handlers.shop_broadcast import CB_HUB, _hub_keyboard
        from app.bot.marketing_panels import SHOP_CAMPAIGN_PANEL_CALLBACK

        both = [*ENTRIES, ("res_broadcast", "📢"), ("res_campaigns", "📣")]
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=both):
            self.assertNotIn(SHOP_CAMPAIGN_PANEL_CALLBACK, _callbacks(reseller_group_hub_keyboard("rewards", MagicMock(), {})))
        self.assertIn(SHOP_CAMPAIGN_PANEL_CALLBACK, _callbacks(_hub_keyboard({})))
        self.assertNotIn(SHOP_CAMPAIGN_PANEL_CALLBACK, _callbacks(_hub_keyboard({}, campaigns=False)))
        self.assertEqual(back_callback_for("res_campaigns"), CB_HUB)

    def test_the_shop_panel_offers_group_messages_only_with_the_broadcast_permission(self) -> None:
        profile = sample_reseller_profile()
        for perms, expected in (("campaigns", False), ("broadcast", True), ("broadcast,campaigns", True)):
            profile.web_permissions = profile.bot_permissions = perms
            with patch("app.bot.reply_keyboards._reseller_capacity_entries", return_value=[]), self.subTest(perms=perms):
                keys = {key for key, _ in _reseller_submenu_entries(profile, ui={})}
                self.assertEqual("res_broadcast" in keys, expected)

    def test_staff_with_campaigns_but_no_group_messages_find_them_in_the_rewards_group(self) -> None:
        from app.bot.marketing_panels import SHOP_CAMPAIGN_PANEL_CALLBACK

        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=[*ENTRIES, ("res_campaigns", "📣")]):
            self.assertIn(SHOP_CAMPAIGN_PANEL_CALLBACK, _callbacks(reseller_group_hub_keyboard("rewards", MagicMock(), {})))
        self.assertEqual(back_callback_for("res_campaigns", nested=False), "nv:res:grp:rewards")

    def test_a_group_keeps_the_entries_buttons_and_backs_up_to_the_home(self) -> None:
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=ENTRIES):
            markup = reseller_group_hub_keyboard("sales", MagicMock(), {})
        self.assertEqual(_callbacks(markup), ["nv:res:ra:res_plans", "nv:res:ra:res_payments", "nv:res:home"])

    def test_a_forged_group_shows_nothing_but_back(self) -> None:
        with patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=ENTRIES):
            self.assertEqual(_callbacks(reseller_group_hub_keyboard("admin", MagicMock(), {})), ["nv:res:home"])

    def test_every_panel_entry_has_a_group(self) -> None:
        grouped = {action for group in RESELLER_GROUPS for action in group.actions} | set(RESELLER_HOME_ACTIONS) | set(NESTED_ACTIONS)
        for mode in ("fixed", "payg"):
            with self.subTest(mode=mode), patch(
                "app.bot.reply_keyboards._reseller_capacity_entries",
                return_value=[("res_addon_packs", "📦"), ("res_renew", "🔄")],
            ):
                entries = _reseller_submenu_entries(
                    sample_reseller_profile(billing_mode=mode), can_add_representative=True, ui={}
                )
                self.assertEqual({key for key, _text in entries} - grouped, set())


class ScreenBackTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_shop_summary_has_a_way_back_to_its_group(self) -> None:
        callback = MagicMock(answer=AsyncMock(), message=MagicMock())
        summary = {"users": 1, "orders": 2, "pending": 0, "tickets": 0}
        with (
            patch.object(reseller, "_actor", AsyncMock(return_value=(5, MagicMock()))),
            patch.object(reseller, "has_bot_perm", return_value=True),
            patch.object(reseller, "reseller_shop_summary", AsyncMock(return_value=summary)),
            patch.object(reseller, "safe_edit_text", AsyncMock()) as shown,
        ):
            await reseller.res_dash(callback, MagicMock(), MagicMock(), is_reseller_bot=True, reseller_owner_id=5)
        self.assertEqual(_callbacks(shown.await_args.kwargs["reply_markup"]), ["nv:res:grp:reports"])

    def test_screens_outside_the_groups_return_to_the_home(self) -> None:
        self.assertEqual(back_callback_for("res_cancellations"), "nv:res:grp:sales")
        self.assertEqual(back_callback_for("res_creds"), "nv:res:home")


class GroupHandlerTests(unittest.IsolatedAsyncioTestCase):
    def _callback(self, data: str) -> MagicMock:
        callback = MagicMock(data=data, answer=AsyncMock())
        callback.message = MagicMock(answer=AsyncMock())
        return callback

    async def test_a_group_opens_in_the_panel_message(self) -> None:
        hub = reseller_hub.ResellerHub(
            shop_id=5,
            profile=MagicMock(),
            ui={},
            can_add_representative=False,
            show_owner_creds=False,
            queue=PendingCounts(),
        )
        callback = self._callback("nv:res:grp:sales")
        with (
            patch.object(reseller_hub, "load_reseller_hub", AsyncMock(return_value=hub)),
            patch("app.bot.reply_keyboards._reseller_submenu_entries", return_value=ENTRIES),
            patch.object(reseller_hub.nav, "set_nav_level", AsyncMock()),
            patch.object(reseller_hub, "present_nav_panel", AsyncMock()) as present,
        ):
            await reseller_hub.nv_res_group(callback, MagicMock(), MagicMock(), AsyncMock(), is_reseller_bot=True, reseller_owner_id=5)
        self.assertIs(present.await_args.args[0], callback.message)
        self.assertEqual(
            _callbacks(present.await_args.kwargs["inline"]), ["nv:res:ra:res_plans", "nv:res:ra:res_payments", "nv:res:home"]
        )

    async def test_a_group_of_an_earlier_release_opens_the_panel_home(self) -> None:
        for retired in ("daily", "shop", "reps"):
            callback = self._callback(f"nv:res:grp:{retired}")
            with (
                self.subTest(group=retired),
                patch("app.bot.handlers.reply_nav.open_reseller_home", AsyncMock()) as home,
                patch.object(reseller_hub, "present_nav_panel", AsyncMock()) as present,
            ):
                await reseller_hub.nv_res_group(
                    callback, MagicMock(), MagicMock(), AsyncMock(), is_reseller_bot=True, reseller_owner_id=5
                )
            present.assert_not_awaited()
            self.assertEqual(home.await_args.kwargs["reseller_owner_id"], 5)
            self.assertTrue(home.await_args.kwargs["is_reseller_bot"])

    async def test_without_shop_access_no_group_opens(self) -> None:
        callback = self._callback("nv:res:grp:customers")
        with (
            patch.object(reseller_hub, "load_reseller_actor", AsyncMock(return_value=(None, None))),
            patch.object(reseller_hub, "present_nav_panel", AsyncMock()) as present,
        ):
            await reseller_hub.nv_res_group(callback, MagicMock(), MagicMock(), AsyncMock(), is_reseller_bot=True, reseller_owner_id=5)
        present.assert_not_awaited()
        callback.message.answer.assert_awaited_once_with(feedback.RESELLER_ACCESS_NOT_FOUND)

    async def test_the_platform_bot_shows_its_own_shop_owner_screen(self) -> None:
        callback = self._callback("nv:res:grp:account")
        with patch("app.bot.handlers.reply_nav.open_reseller_home", AsyncMock()) as home:
            await reseller_hub.nv_res_group(callback, MagicMock(), MagicMock(), AsyncMock(), is_reseller_bot=False)
        self.assertFalse(home.await_args.kwargs["is_reseller_bot"])


class SubRepresentativeFormTests(unittest.TestCase):
    def test_the_forms_and_the_list_lead_back_to_the_list_and_the_panel_home(self) -> None:
        for wizard in (reseller_reps.CREATE_WIZARD, reseller_reps.SHARE_WIZARD):
            self.assertEqual(wizard.back(None), PANEL_CALLBACK)
        last_row = list_markup(page_of([], 0, 10), {}, may_create=False).inline_keyboard[-1]
        self.assertEqual(last_row[-1].callback_data, "nv:res:home")


if __name__ == "__main__":
    unittest.main()
