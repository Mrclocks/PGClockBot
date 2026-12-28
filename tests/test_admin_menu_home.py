"""The owner's admin panel: search and the command center, eight doors, open work first, and every screen one tap from its parent."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from sqlalchemy.exc import OperationalError

from app.bot import admin_menu
from app.bot.admin_menu_entries import SupportExtras
from app.bot.command_catalog import admin_command_entries
from app.bot.handlers import admin_menu_nav, admin_settings, nav_hubs, reply_nav
from app.bot.handlers.settings_labels import resolve_sub, sub_back
from app.bot.nav_inline import (
    admin_backup_hub_keyboard,
    admin_broadcast_hub_keyboard,
    admin_loyalty_manage_hub_keyboard,
    admin_marketing_hub_keyboard,
    admin_plans_audience_hub_keyboard,
    admin_resellers_hub_keyboard,
    admin_settings_group_keyboard,
    admin_settings_hub_keyboard,
    admin_users_hub_keyboard,
)
from app.bot.pg_hub import FULL_ACCESS, pg_hub_keyboard
from app.bot.payg_review_entries import PAYG_REVIEW_CALLBACK
from app.bot.settings_groups import GROUPS, back_from_door, back_from_section
from app.services.admin_counters import PendingCounts, platform_pending_counts
from app.services.admin_home_summary import PAYMENTS_OFF_LINE, admin_home_lines, payments_blocked, today_line
from app.services.menu_appearance import customized_appearance_count, customized_appearance_line
from app.services.menu_rows import serialize_layout, setting_key
from app.services.quick_switches import PAYMENT_METHOD_KEYS
from app.services.retired_text_defaults import refresh_retired_defaults
from app.services.users import DEFAULT_SETTINGS

DOORS = [
    "nv:adm:users",
    "nv:adm:resellers",
    "nv:adm:plans",
    "nv:adm:marketing",
    "nv:adm:broadcast",
    "nv:adm:support",
    "nv:adm:reports",
    "nv:adm:settings",
]
HOME_TOOLS = ["cmd:s", "cmd:h"]


def _rows(markup) -> list[list[str]]:
    return [[b.callback_data for b in row] for row in markup.inline_keyboard]


def _callbacks(markup) -> list[str]:
    return [data for row in _rows(markup) for data in row]


def _texts(markup) -> list[str]:
    return [b.text for row in markup.inline_keyboard for b in row]


def _ui(**overrides: str) -> dict[str, str]:
    ui = dict(DEFAULT_SETTINGS)
    ui.update(overrides)
    return ui


def _payments_on() -> dict[str, str]:
    return _ui(**{**{key: "0" for key in PAYMENT_METHOD_KEYS}, "pay_card_enabled": "1"})


class HomeKeyboardTests(unittest.TestCase):
    def test_tools_then_eight_doors_in_pairs_then_the_main_menu(self) -> None:
        rows = _rows(admin_menu.admin_home_keyboard(_ui()))
        self.assertEqual(rows[0], HOME_TOOLS)
        self.assertEqual(rows[1:5], [DOORS[i : i + 2] for i in range(0, 8, 2)])
        # The action center and PasarGuard close the home.
        self.assertEqual(rows[5:], [["inb:l", "nv:adm:pg"], ["menu:home"]])

    def test_open_work_comes_first_and_only_while_there_is_some(self) -> None:
        quiet = _rows(admin_menu.admin_home_keyboard(_ui(), queue=PendingCounts()))
        busy = _rows(admin_menu.admin_home_keyboard(_ui(), queue=PendingCounts(payments=3, deliveries=1)))
        self.assertEqual(quiet[0], HOME_TOOLS)
        self.assertEqual(busy[0], ["adm:payments", "stk:l:0"])
        self.assertEqual(busy[1:], quiet)

    def test_search_is_the_only_blue_button_on_the_home(self) -> None:
        markup = admin_menu.admin_home_keyboard(_ui())
        styled = {b.callback_data: b.style for row in markup.inline_keyboard for b in row if b.style}
        self.assertEqual(styled, {"cmd:s": "primary"})

    def test_renamed_and_recolored_doors_keep_the_owner_choice(self) -> None:
        markup = admin_menu.admin_home_keyboard(_ui(btn_adm_users="مشتری‌ها", btn_style_adm_users="success"))
        door = next(b for row in markup.inline_keyboard for b in row if b.callback_data == "nv:adm:users")
        self.assertEqual((door.text, door.style), ("مشتری‌ها", "success"))

    def test_every_callback_fits_telegram(self) -> None:
        for build in (
            admin_menu.admin_home_keyboard,
            admin_menu.admin_reports_hub_keyboard,
            admin_menu.admin_appearance_keyboard,
        ):
            for data in _callbacks(build(_ui())):
                self.assertLessEqual(len(data.encode()), 64, data)


class ScreenParentTests(unittest.TestCase):
    def test_every_door_backs_to_the_admin_home(self) -> None:
        ui = _ui()
        for name, markup in {
            "users": admin_users_hub_keyboard(ui),
            "resellers": admin_resellers_hub_keyboard(ui),
            "sales": admin_plans_audience_hub_keyboard(ui),
            "rewards": admin_marketing_hub_keyboard(ui),
            "broadcast": admin_broadcast_hub_keyboard(ui),
            "reports": admin_menu.admin_reports_hub_keyboard(ui),
            "support": admin_menu.admin_support_hub_keyboard(ui),
            "settings": admin_settings_hub_keyboard(ui),
        }.items():
            with self.subTest(door=name):
                self.assertEqual(_rows(markup)[-1], ["nv:adm:home"])

    def test_settings_screens_back_to_their_group_and_groups_to_settings(self) -> None:
        ui = _ui()
        self.assertEqual(_rows(admin_menu.admin_appearance_keyboard(ui))[-1], ["adm:st:grp:bot"])
        self.assertEqual(_rows(admin_backup_hub_keyboard(ui))[-1], ["adm:st:grp:system"])
        for group in GROUPS:
            self.assertEqual(_rows(admin_settings_group_keyboard(group, ui))[-1], ["nv:adm:settings"])

    def test_a_grouped_section_backs_to_its_group(self) -> None:
        expected = {"menu": "adm:st:look", "labels": "adm:st:look", "guides": "adm:st:sec:support"}
        for sec_id, back in expected.items():
            self.assertEqual(admin_settings.SECTIONS[sec_id]["back"], back)
        for sec_id in ("shop", "texts", "pay", "buy", "trial", "access", "support", "limits", "notify"):
            self.assertNotIn("back", admin_settings.SECTIONS[sec_id])

    def test_every_settings_section_is_in_exactly_one_group_of_the_menu(self) -> None:
        ui = _ui()
        hub = _callbacks(admin_settings_hub_keyboard(ui))
        shown = list(hub)
        for group in GROUPS:
            self.assertIn(group.callback, hub)
            shown += _callbacks(admin_settings_group_keyboard(group, ui))
        shown += _callbacks(admin_resellers_hub_keyboard(ui))
        for sec_id in admin_settings.HUB_ORDER:
            target = "adm:st:look" if sec_id == "menu" else f"adm:st:sec:{sec_id}"
            self.assertEqual(shown.count(target), 1, sec_id)
        for door in ("ed:a:h", "nv:adm:backup", "scl:h", "opg:h", "ssr:l:0", "srv:h", "qlk:v"):
            self.assertEqual(shown.count(door), 1, door)
        for elsewhere in ("cmd:h", "nv:adm:pg"):
            self.assertNotIn(elsewhere, shown)

    def test_the_settings_menu_has_five_subjects(self) -> None:
        hub = _callbacks(admin_settings_hub_keyboard(_ui()))
        self.assertEqual(len([data for data in hub if data.startswith("adm:st:")]), 5)

    def test_a_section_backs_to_the_group_that_lists_it(self) -> None:
        self.assertEqual(back_from_section("pay"), "adm:st:grp:sale")
        self.assertEqual(back_from_section("support"), "adm:st:grp:customer")
        self.assertEqual(back_from_section("notify"), "nv:adm:settings")

    def test_a_setting_of_one_menu_returns_to_that_menu(self) -> None:
        self.assertEqual(back_from_section("resellers"), "nv:adm:resellers")
        self.assertEqual(back_from_section("loyalty"), "nv:adm:marketing")
        self.assertEqual(sub_back("adm", "loyalty", "invite"), "nv:adm:marketing")
        self.assertEqual(sub_back("adm", "loyalty", "wheel"), "nv:adm:loy:settings")
        # A shop keeps «باشگاه و دعوت» in its own settings.
        self.assertEqual(sub_back("res", "loyalty", "invite"), "res:st:sec:loyalty")

    def test_the_upkeep_screens_return_to_the_system_settings(self) -> None:
        for door in ("nv:adm:backup", "scl:h", "opg:h", "ssr:l:0", "srv:h"):
            self.assertEqual(back_from_door(door), "adm:st:grp:system")
        self.assertEqual(back_from_door("qlk:v"), "adm:st:grp:customer")

    def test_the_discount_code_switch_is_a_payment_setting(self) -> None:
        old_button = resolve_sub(admin_settings.SECTIONS, "loyalty", "discount")
        self.assertEqual((old_button[0], old_button[1][2][0][0]), ("pay", "pay_discount_enabled"))

    def test_a_layout_saved_before_the_change_keeps_its_order_and_gains_the_new_buttons(self) -> None:
        saved = [["nv:adm:reports", "nv:adm:users"], ["nv:adm:pg"]]
        home = _callbacks(admin_menu.admin_home_keyboard(_ui(**{setting_key("a.home"): serialize_layout(saved)})))
        self.assertLess(home.index("nv:adm:reports"), home.index("nv:adm:users"))
        self.assertEqual(sorted(home), sorted(_callbacks(admin_menu.admin_home_keyboard(_ui()))))
        # The system group no longer holds PasarGuard and gained the upkeep screens.
        ui = _ui(**{setting_key("a.settings.system"): serialize_layout([["qlk:v", "nv:adm:pg"], ["nv:adm:backup"]])})
        system = _callbacks(admin_settings_group_keyboard(GROUPS[-1], ui))
        self.assertEqual(sorted(system), sorted(["nv:adm:backup", "scl:h", "opg:h", "ssr:l:0", "srv:h", "nv:adm:settings"]))

    def test_the_invite_text_is_edited_in_one_place(self) -> None:
        ui = _ui()
        self.assertIn("adm:st:sub:loyalty:invite", _callbacks(admin_marketing_hub_keyboard(ui)))
        self.assertNotIn("nv:adm:loy:reftext", _callbacks(admin_loyalty_manage_hub_keyboard(ui)))

    def test_the_search_places_a_setting_under_the_menu_that_opens_it(self) -> None:
        paths = {entry.target: entry.path for entry in admin_command_entries(_ui(), admin_settings.SECTIONS) if entry.target.startswith("adm:st:sub:")}
        self.assertIn("نمایندگان › تنظیمات نمایندگان", paths["adm:st:sub:resellers:payg"])
        self.assertNotIn("تنظیمات سریع", paths["adm:st:sub:resellers:payg"])

    def test_moved_leaves_sit_in_their_new_screens(self) -> None:
        ui = _ui()
        self.assertIn("adm:tickets", _callbacks(admin_menu.admin_support_hub_keyboard(ui)))
        self.assertNotIn("adm:tickets", _callbacks(admin_users_hub_keyboard(ui)))
        self.assertIn("adm:orders", _callbacks(admin_plans_audience_hub_keyboard(ui)))
        self.assertIn("adm:payments", _callbacks(admin_plans_audience_hub_keyboard(ui)))
        self.assertIn("adm:dash", _callbacks(admin_menu.admin_reports_hub_keyboard(ui)))
        self.assertIn("cma:home:0", _callbacks(pg_hub_keyboard(ui, FULL_ACCESS, is_owner=True)))
        # The menu editor opens from the settings hub itself, so «🎨 ظاهر و دکمه‌ها» does not repeat it.
        self.assertNotIn("ed:a:h", _callbacks(admin_menu.admin_appearance_keyboard(ui)))
        self.assertIn("adm:st:sec:backup", _callbacks(admin_backup_hub_keyboard(ui)))

    def test_shop_panels_never_get_the_owner_server_buttons(self) -> None:
        shop = _callbacks(pg_hub_keyboard(_ui(), FULL_ACCESS, back_callback="nv:res:home"))
        self.assertNotIn("cma:home:0", shop)
        self.assertNotIn("ogb:l", shop)

    def test_the_owner_search_finds_every_door_and_grouped_section(self) -> None:
        targets = {entry.target for entry in admin_command_entries(_ui(), admin_settings.SECTIONS)}
        self.assertLessEqual(set(DOORS), targets)
        self.assertLessEqual({"adm:st:look", "adm:dash", "ed:a:h"}, targets)


class BadgeTests(unittest.TestCase):
    def test_sub_screens_carry_their_own_queue(self) -> None:
        ui = _ui()
        self.assertIn("🎫 تیکت‌ها (۲)", _texts(admin_menu.admin_support_hub_keyboard(ui, pending_tickets=2)))
        sales = _texts(admin_plans_audience_hub_keyboard(ui, pending_deliveries=1, pending_payments=4))
        self.assertIn("🛒 سفارش‌ها (۱)", sales)
        self.assertIn("🧾 رسیدها (۴)", sales)

    def test_payg_review_shows_only_while_charges_wait(self) -> None:
        self.assertNotIn(PAYG_REVIEW_CALLBACK, _callbacks(admin_resellers_hub_keyboard(_ui())))
        self.assertIn(PAYG_REVIEW_CALLBACK, _callbacks(admin_resellers_hub_keyboard(_ui(), pending_payg_review=2)))

    def test_outage_board_shows_while_reports_are_on_or_an_incident_is_open(self) -> None:
        support = admin_menu.admin_support_hub_keyboard
        self.assertNotIn("ogb:l", _callbacks(support(_ui(), extras=SupportExtras())))
        self.assertIn("ogb:l", _callbacks(support(_ui(), extras=SupportExtras(show_outages=True))))
        self.assertIn("ogb:l", _callbacks(support(_ui(), extras=SupportExtras(open_outages=1))))
        self.assertNotIn("ogb:l", _callbacks(pg_hub_keyboard(_ui(), FULL_ACCESS, is_owner=True)))

    def test_payment_button_is_marked_only_while_nobody_can_pay(self) -> None:
        sale = next(group for group in GROUPS if group.key == "sale")
        for warning, mark in ((True, " ⚠️"), (False, "")):
            with self.subTest(warning=warning):
                hub = _texts(admin_settings_hub_keyboard(_ui(), payment_warning=warning))
                group = _texts(admin_settings_group_keyboard(sale, _ui(), payment_warning=warning))
                self.assertIn(f"💳 فروش و پرداخت{mark}", hub)
                self.assertIn(f"💳 پرداخت{mark}", group)


class HomeSummaryTests(unittest.IsolatedAsyncioTestCase):
    def test_payments_are_blocked_only_when_every_method_is_off(self) -> None:
        self.assertTrue(payments_blocked(_ui(**{key: "0" for key in PAYMENT_METHOD_KEYS})))
        self.assertFalse(payments_blocked(_payments_on()))

    def test_today_line_uses_persian_digits(self) -> None:
        line = today_line(orders=14, revenue=2_400_000)
        self.assertIn("۱۴ فروش", line)
        self.assertIn("۲٬۴۰۰٬۰۰۰", line)

    async def test_lines_show_today_and_the_payment_gap(self) -> None:
        summary = {"revenue": 120_000, "orders": 3, "yesterday": 0, "change_pct": None}
        with patch("app.services.admin_home_summary.today_summary", AsyncMock(return_value=summary)) as today:
            blocked = await admin_home_lines(MagicMock(), _ui(**{key: "0" for key in PAYMENT_METHOD_KEYS}))
            ready = await admin_home_lines(MagicMock(), _payments_on())
        self.assertEqual(today.await_args.kwargs, {"reseller_id": None})
        self.assertEqual(blocked, [today_line(orders=3, revenue=120_000), PAYMENTS_OFF_LINE])
        self.assertEqual(ready, [today_line(orders=3, revenue=120_000)])

    async def test_a_failed_queue_count_shows_no_badge_and_rolls_back(self) -> None:
        session = MagicMock(rollback=AsyncMock())
        failure = OperationalError("select", {}, Exception("down"))
        with patch("app.services.admin_counters.pending_counts", AsyncMock(side_effect=failure)):
            counts = await platform_pending_counts(session)
        self.assertEqual(counts, PendingCounts())
        session.rollback.assert_awaited_once()


class AppearanceNoteTests(unittest.TestCase):
    def test_untouched_menus_have_no_note(self) -> None:
        self.assertEqual(customized_appearance_count(dict(DEFAULT_SETTINGS), DEFAULT_SETTINGS), 0)
        self.assertEqual(customized_appearance_line(0), "")

    def test_texts_colors_titles_and_layouts_count_other_settings_do_not(self) -> None:
        ui = _ui(
            btn_adm_users="مشتری‌ها",
            btn_style_adm_users="danger",
            screen_title_a_home="🚀 مدیریت",
            menu_rows_a_home="[[0, 1]]",
            shop_title="فروشگاه دیگر",
        )
        self.assertEqual(customized_appearance_count(ui, DEFAULT_SETTINGS), 4)
        self.assertIn("۴ مورد", customized_appearance_line(4))

    def test_appearance_screen_says_how_much_was_changed(self) -> None:
        text = admin_menu_nav.settings_group_text(_ui(btn_adm_users="مشتری‌ها"), "a.look")
        self.assertIn("● ۱ مورد", text)
        self.assertNotIn("●", admin_menu_nav.settings_group_text(_ui(), "a.look"))


class MigrationTests(unittest.TestCase):
    def test_chosen_colors_stay_even_when_they_equal_an_earlier_default(self) -> None:
        stored = {"btn_style_adm_users": "success", "btn_style_adm_orders": "danger", "btn_style_adm_command_center": "primary"}
        refreshed = refresh_retired_defaults(dict(stored), DEFAULT_SETTINGS)
        self.assertEqual(refreshed, stored)

    def test_untouched_old_labels_follow_the_new_wording_and_edited_ones_stay(self) -> None:
        stored = {"btn_adm_hub_marketing": "🎯 بازاریابی", "btn_adm_plans": "📦 محصولات من"}
        refreshed = refresh_retired_defaults(dict(stored), DEFAULT_SETTINGS)
        self.assertEqual(refreshed["btn_adm_hub_marketing"], "🎁 تخفیف و جوایز")
        self.assertEqual(refreshed["btn_adm_plans"], "📦 محصولات من")


def _owner_patches(*, owner: bool, ui: dict[str, str] | None = None):
    return (
        patch("app.bot.auth.is_bot_owner_principal", AsyncMock(return_value=owner)),
        patch("app.bot.nav_inline.present_nav_panel", AsyncMock()),
        patch.object(reply_nav, "get_all_settings", AsyncMock(return_value=ui or _payments_on())),
        patch.object(admin_menu_nav, "get_all_settings", AsyncMock(return_value=ui or _payments_on())),
    )


class OpenHomeTests(unittest.IsolatedAsyncioTestCase):
    async def _open(self, *, owner: bool, ui: dict[str, str] | None = None, reseller_bot: bool = False):
        message = MagicMock(answer=AsyncMock())
        settings_patch = patch.object(reply_nav, "get_all_settings", AsyncMock(return_value=ui or _payments_on()))
        with (
            patch("app.bot.auth.is_bot_owner_principal", AsyncMock(return_value=owner)),
            settings_patch,
            patch.object(reply_nav, "platform_pending_counts", AsyncMock(return_value=PendingCounts(tickets=2))),
            patch("app.services.admin_home_summary.today_summary", AsyncMock(
                return_value={"revenue": 50_000, "orders": 1, "yesterday": 0, "change_pct": None}
            )),
            patch("app.bot.nav_inline.present_nav_panel", AsyncMock()) as present,
        ):
            await reply_nav.open_admin_home(message, MagicMock(), MagicMock(id=1), None, is_reseller_bot=reseller_bot)
        return message, present

    async def test_owner_sees_today_open_work_and_the_doors(self) -> None:
        _message, present = await self._open(owner=True)
        text = present.await_args.kwargs["text"]
        self.assertIn(today_line(orders=1, revenue=50_000), text)
        self.assertIn("تیکت", text)
        self.assertNotIn(PAYMENTS_OFF_LINE, text)
        self.assertEqual(_rows(present.await_args.kwargs["inline"])[0], ["adm:tickets"])

    async def test_owner_is_told_when_nobody_can_pay(self) -> None:
        _message, present = await self._open(owner=True, ui=_ui(**{key: "0" for key in PAYMENT_METHOD_KEYS}))
        self.assertIn(PAYMENTS_OFF_LINE, present.await_args.kwargs["text"])

    async def test_non_owner_and_shop_bot_see_nothing(self) -> None:
        for owner, reseller_bot in ((False, False), (True, True)):
            with self.subTest(owner=owner, reseller_bot=reseller_bot):
                message, present = await self._open(owner=owner, reseller_bot=reseller_bot)
                present.assert_not_awaited()
                message.answer.assert_awaited()


class NewScreenHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def _press(self, data: str, *, owner: bool, ui: dict[str, str] | None = None):
        callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock(answer=AsyncMock()))
        state = FSMContext(MemoryStorage(), StorageKey(bot_id=1, chat_id=1, user_id=1))
        owner_patch, present_patch, reply_settings, menu_settings = _owner_patches(owner=owner, ui=ui)
        counts = (
            patch.object(admin_menu_nav, "platform_pending_counts", AsyncMock(return_value=PendingCounts(tickets=2))),
            patch.object(admin_menu_nav, "platform_open_outages", AsyncMock(return_value=1)),
        )
        with owner_patch, present_patch as present, reply_settings, menu_settings, counts[0], counts[1]:
            if data == "nv:adm:reports":
                await admin_menu_nav.nv_adm_reports(callback, MagicMock(), MagicMock(id=1), state)
            elif data == "nv:adm:support":
                await admin_menu_nav.nv_adm_support(callback, MagicMock(), MagicMock(id=1), state)
            else:
                await admin_menu_nav.adm_settings_group(callback, MagicMock(), MagicMock(id=1), state)
        return callback, present

    async def test_owner_opens_reports_and_each_settings_group(self) -> None:
        expected = {
            "nv:adm:reports": "adm:dash",
            "nv:adm:support": "adm:tickets",
            "adm:st:look": "bcl:a:g",
        }
        for data, leaf in expected.items():
            with self.subTest(data=data):
                _callback, present = await self._press(data, owner=True)
                self.assertIn(leaf, _callbacks(present.await_args.kwargs["inline"]))

    async def test_non_owner_cannot_open_the_new_screens(self) -> None:
        for data in ("nv:adm:reports", "nv:adm:support", "adm:st:look"):
            with self.subTest(data=data):
                callback, present = await self._press(data, owner=False)
                present.assert_not_awaited()
                callback.message.answer.assert_awaited()

    async def test_support_shows_open_tickets_and_outages_and_backs_to_the_home(self) -> None:
        _callback, present = await self._press("nv:adm:support", owner=True)
        markup = present.await_args.kwargs["inline"]
        self.assertIn("🎫 تیکت‌ها (۲)", _texts(markup))
        self.assertIn("ogb:l", _callbacks(markup))
        self.assertEqual(_rows(markup)[-1], ["nv:adm:home"])
        self.assertIn("۱", present.await_args.kwargs["text"])

    async def test_buttons_of_the_removed_group_hubs_open_the_home(self) -> None:
        for data in ("nv:adm:ops", "nv:adm:people", "nv:adm:product", "nv:adm:system"):
            with self.subTest(data=data):
                callback = MagicMock(data=data, answer=AsyncMock(), message=MagicMock())
                with patch.object(reply_nav, "open_admin_home", AsyncMock()) as home:
                    await nav_hubs.nv_adm_retired_hub(callback, MagicMock(), MagicMock(), AsyncMock())
                home.assert_awaited_once()
                self.assertFalse(home.await_args.kwargs["push"])



class ReplyKeyboardSettingsTests(unittest.IsolatedAsyncioTestCase):
    async def _tap(self, section: str) -> tuple[AsyncMock, AsyncMock]:
        with (
            patch.object(admin_menu_nav, "open_settings_group", AsyncMock()) as group,
            patch.object(reply_nav, "_soft_admin", AsyncMock()) as soft,
        ):
            await reply_nav.open_admin_settings_button(MagicMock(), MagicMock(), MagicMock(), section)
        return group, soft

    async def test_grouped_subjects_open_their_group_like_the_inline_hub(self) -> None:
        expected = {"menu": "adm:st:look"}
        for section, group_callback in expected.items():
            with self.subTest(section=section):
                group, soft = await self._tap(section)
                self.assertEqual(group.await_args.args[3], group_callback)
                soft.assert_not_awaited()

    async def test_other_subjects_open_their_section(self) -> None:
        for section, data in (
            ("pay", "adm:st:sec:pay"),
            ("buy", "adm:st:sec:buy"),
            ("support", "adm:st:sec:support"),
            ("service", "adm:st:sec:access"),
        ):
            with self.subTest(section=section):
                group, soft = await self._tap(section)
                group.assert_not_awaited()
                self.assertEqual(soft.await_args.args[3], data)

if __name__ == "__main__":
    unittest.main()
