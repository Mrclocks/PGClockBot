"""Role pickers of a reseller package show what each PasarGuard role limits, on the web panel and in the bot."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app.bot.handlers import admin_plans
from app.services.pg_role_capacity import (
    NO_USER_CAP,
    ROLE_CAPACITY_HINT,
    ROLE_CAPACITY_HINT_PAYG,
    load_role_choices,
    role_choice,
)
from tests.test_plan_pages_routes import PlanPagesHarness
from tests.test_update_owner_only import OWNER_SESSION

GB = 1024**3
OPERATOR = {"id": 4, "name": "اپراتور", "limits": {"max_users": 20, "data_limit_max": 20 * GB}}
OPEN_ROLE = {"id": 5, "name": "آزاد", "limits": {"max_users": None, "data_limit_max": None}}


class RoleChoiceLabelTests(unittest.TestCase):
    def test_a_limited_role_shows_its_user_cap_and_per_user_volume_in_persian_digits(self) -> None:
        self.assertEqual(role_choice(OPERATOR).label, "اپراتور — حداکثر ۲۰ کاربر · هر کاربر تا ۲۰ گیگ")

    def test_a_role_without_a_user_cap_says_so(self) -> None:
        self.assertEqual(role_choice(OPEN_ROLE).label, f"آزاد — {NO_USER_CAP}")

    def test_a_role_from_the_names_only_list_shows_just_its_name(self) -> None:
        self.assertEqual(role_choice({"id": 6, "name": "فروش"}).label, "فروش")

    def test_a_role_without_a_usable_id_is_left_out(self) -> None:
        for bad_id in (None, 0, -2, True, "x"):
            self.assertIsNone(role_choice({"id": bad_id, "name": "n"}))


class LoadRoleChoicesTests(unittest.IsolatedAsyncioTestCase):
    async def test_roles_come_with_limits_when_the_full_list_is_readable(self) -> None:
        panel = SimpleNamespace(
            get_admin_roles_with_limits=AsyncMock(return_value=[OPERATOR]),
            get_admin_roles=AsyncMock(return_value=[]),
        )
        choices = await load_role_choices(panel)
        self.assertEqual([(c.id, c.max_users) for c in choices], [(4, 20)])
        panel.get_admin_roles.assert_not_awaited()

    async def test_an_unreadable_full_list_falls_back_to_role_names(self) -> None:
        panel = SimpleNamespace(
            get_admin_roles_with_limits=AsyncMock(side_effect=RuntimeError("403")),
            get_admin_roles=AsyncMock(return_value=[{"id": 4, "name": "اپراتور"}]),
        )
        choices = await load_role_choices(panel)
        self.assertEqual([c.label for c in choices], ["اپراتور"])

    async def test_no_readable_list_offers_no_roles(self) -> None:
        panel = SimpleNamespace(
            get_admin_roles_with_limits=AsyncMock(side_effect=RuntimeError("down")),
            get_admin_roles=AsyncMock(side_effect=RuntimeError("down")),
        )
        self.assertEqual(await load_role_choices(panel), [])


class PlansPageRolePickerTests(PlanPagesHarness):
    async def test_the_new_package_form_labels_roles_with_their_limits_and_explains_them(self) -> None:
        hostile = {"id": 9, "name": "<script>x</script>", "limits": {"max_users": 3}}
        self.panel.get_admin_roles_with_limits = AsyncMock(return_value=[OPERATOR, hostile])
        response = await self.call(OWNER_SESSION, "GET", "/plans")
        self.assertEqual(response.status_code, 200)
        self.assertIn("اپراتور — حداکثر ۲۰ کاربر · هر کاربر تا ۲۰ گیگ", response.text)
        self.assertIn(ROLE_CAPACITY_HINT, response.text)
        self.assertIn(ROLE_CAPACITY_HINT_PAYG, response.text)
        self.assertNotIn("<script>x</script>", response.text)
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", response.text)


class BotRolePickerTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_bot_picker_labels_roles_with_their_limits_and_explains_them(self) -> None:
        panel = MagicMock()
        panel.get_admin_roles_with_limits = AsyncMock(return_value=[OPERATOR, OPEN_ROLE])
        edit = AsyncMock()
        with patch.object(admin_plans, "get_pg", return_value=panel), patch.object(admin_plans, "safe_edit_text", edit):
            await admin_plans._show_resplan_role_picker(MagicMock(), plan_id=12)
        text = edit.await_args.args[1]
        buttons = [row[0] for row in edit.await_args.kwargs["reply_markup"].inline_keyboard]
        self.assertIn(ROLE_CAPACITY_HINT, text)
        self.assertIn(ROLE_CAPACITY_HINT_PAYG, text)
        self.assertEqual(buttons.pop(0).callback_data, "adm:resplan:edit:setrole:12:0")
        self.assertEqual(buttons[0].text, "#4 — اپراتور — حداکثر ۲۰ کاربر · هر کاربر تا ۲۰ گیگ")
        self.assertEqual(buttons[0].callback_data, "adm:resplan:edit:setrole:12:4")
        self.assertEqual(buttons[1].text, f"#5 — آزاد — {NO_USER_CAP}")


if __name__ == "__main__":
    unittest.main()
