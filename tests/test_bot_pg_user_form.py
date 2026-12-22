"""Creating and editing a PasarGuard user, and adding a node, on one form of the bot."""

from __future__ import annotations

from unittest.mock import AsyncMock

from app.bot.handlers.pg_forms_bot import FORM_CLOSED
from app.services import bot_feedback_texts as feedback
from app.services.credential_policy import USERNAME_TAKEN_MESSAGE
from app.services.pasarguard import PasarGuardError
from app.services.pg_user_write import GROUPS_UNREAD, TEMPLATE_REQUIRED
from app.services.provision_gate import ProvisionError
from tests.bot_pg_case import BotPgCase
from tests.pg_role_panel import GB

USERS_ALL = {"read": {"scope": 1}, "create": True, "update": {"scope": 1}}
GROUPS = {"read": True, "read_simple": True}
FORM = "pgf:o:user:"


class OwnerUserFormTests(BotPgCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.as_owner()

    async def test_a_custom_user_is_created_with_the_chosen_group_and_limits(self) -> None:
        await self.press("adm:pg:create")
        await self.answer("✏️ نام کاربری", "vpn_01")
        await self.tap("🔁 نوع ساخت", "📋 گروه‌ها", "⬜ یک", "⬅️")
        await self.answer("✏️ حجم", "۵")
        await self.tap("✏️ مدت", "بدون انقضا", "✅ ساخت کاربر")
        ((call, sent),) = self.panel.writes
        self.assertEqual((call, sent["username"], sent["group_ids"], sent["data_limit"]),
                         ("create_user", "vpn_01", [1], 5 * GB))
        self.assertFalse(sent.get("expire"))
        self.assertIn("ساخته شد", self.text)
        await self.tap("👤 کارت کاربر")
        self.assertIn(f"{FORM}7", self.data)

    async def test_a_template_user_needs_a_template_and_hides_the_custom_limits(self) -> None:
        await self.press("adm:pg:create")
        self.assertNotIn("حجم", self.text)
        await self.answer("✏️ نام کاربری", "vpn_02")
        await self.tap("✅ ساخت کاربر")
        self.assertEqual((self.panel.writes, self.alerts[-1]), ([], TEMPLATE_REQUIRED))
        await self.tap("🔁 تمپلیت", "✅ ساخت کاربر")
        ((call, sent),) = self.panel.writes
        self.assertEqual((call, sent["user_template_id"]), ("create_from_template", 4))

    async def test_a_taken_name_is_told_and_the_typed_values_stay(self) -> None:
        refusal = PasarGuardError("failed (409)", 409, {"detail": "User already exists"})
        self.panel.create_user_from_template = AsyncMock(side_effect=refusal)
        await self.press("adm:pg:create")
        await self.answer("✏️ نام کاربری", "vpn_03")
        await self.tap("🔁 تمپلیت", "✅ ساخت کاربر")
        self.assertIn(USERNAME_TAKEN_MESSAGE, self.alerts[-1])
        await self.tap("✅ ساخت کاربر")
        self.assertEqual(self.panel.create_user_from_template.await_count, 2)

    async def test_a_closed_quota_stops_both_ways_of_creating(self) -> None:
        self.start("app.services.pg_user_write.assert_provision_create", AsyncMock(side_effect=ProvisionError("سقف پر است")))
        for steps in (("🔁 تمپلیت",), ("🔁 نوع ساخت", "📋 گروه‌ها", "⬜ یک", "⬅️")):
            with self.subTest(steps=steps):
                await self.press("adm:pg:create")
                await self.answer("✏️ نام کاربری", "vpn_04")
                await self.tap(*steps, "✅ ساخت کاربر")
                self.assertEqual((self.panel.writes, self.alerts[-1]), ([], "سقف پر است"))

    async def test_a_group_is_required_while_groups_are_offered(self) -> None:
        await self.press("adm:pg:create")
        await self.answer("✏️ نام کاربری", "vpn_05")
        await self.tap("🔁 نوع ساخت", "✅ ساخت کاربر")
        self.assertEqual(self.panel.writes, [])
        self.assertIn("حداقل یک گروه", self.alerts[-1])

    async def test_a_failed_group_read_opens_no_form_and_a_refused_one_leaves_the_groups_to_the_panel(self) -> None:
        self.panel.get_groups_simple = AsyncMock(side_effect=PasarGuardError("down", 502))
        await self.press("adm:pg:create")
        self.assertEqual(self.alerts, [GROUPS_UNREAD])
        self.panel.get_groups_simple = AsyncMock(side_effect=PasarGuardError("denied", 403))
        await self.press("adm:pg:create")
        await self.answer("✏️ نام کاربری", "vpn_06")
        await self.tap("🔁 نوع ساخت", "✅ ساخت کاربر")
        ((_call, sent),) = self.panel.writes
        self.assertNotIn("group_ids", sent)

    async def test_an_edit_sends_only_what_changed(self) -> None:
        await self.press(f"{FORM}7")
        await self.tap("✏️ یادداشت", "پاک", "✅ ذخیره")
        ((_call, user_id, sent),) = self.panel.writes
        self.assertEqual((user_id, sent["note"]), (7, ""))
        self.assertFalse({"data_limit", "expire", "hwid_limit", "group_ids"} & set(sent))

    async def test_unlimited_devices_are_one_tap_and_read_as_words(self) -> None:
        await self.press(f"{FORM}7")
        await self.tap("✏️ سقف دستگاه", "نامحدود")
        self.assertIn("سقف دستگاه: <b>♾ نامحدود</b>", self.text)
        await self.tap("✅ ذخیره")
        ((_call, _user_id, sent),) = self.panel.writes
        self.assertEqual(sent["hwid_limit"], 0)

    async def test_a_group_the_account_does_not_see_is_not_a_change(self) -> None:
        shown = self.panel.get_user_by_id

        async def with_hidden_group(user_id: int, **kwargs: object) -> dict:
            return {**await shown(user_id, **kwargs), "group_ids": [1, 77]}

        self.panel.get_user_by_id = with_hidden_group
        await self.press(f"{FORM}7")
        await self.answer("✏️ یادداشت", "vip")
        await self.tap("✅ ذخیره")
        ((_call, _user_id, sent),) = self.panel.writes
        self.assertNotIn("group_ids", sent)

    async def test_buttons_of_earlier_messages_open_the_form_or_say_it_is_closed(self) -> None:
        for data, title in (
            ("adm:pg:create:tpl", "کاربر تازه"), ("adm:pg:create:custom", "کاربر تازه"), ("adm:pg:ncreate", "نود تازه"),
            ("adm:pg:u:7:edit", "ویرایش u7"), ("adm:pg:u:7:ed:gb", "ویرایش u7"), ("pgx:u:7", "u7"),
        ):
            with self.subTest(data=data):
                await self.press(data)
                self.assertIn(title, self.text)
        for data in ("adm:pg:settpl:4", "adm:pg:toggrp:1", "adm:pg:grpdone", "adm:pg:edgrp:1", "adm:pg:edgrpdone",
                     "adm:pg:nconn:grpc"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(self.alerts, [FORM_CLOSED])
        self.assertEqual(self.panel.writes, [])

    async def test_a_search_left_open_does_not_take_what_is_typed_into_the_form(self) -> None:
        await self.press("adm:pg:search")
        await self.press("adm:pg:create")
        self.panel.get_users = AsyncMock()
        await self.chat.type("not a search")
        self.panel.get_users.assert_not_awaited()

    async def test_a_node_is_added_on_one_screen_and_its_key_leaves_the_chat(self) -> None:
        await self.press("adm:pg:nodes")
        await self.tap("➕ ساخت نود")
        self.assertIn("نود تازه", self.text)
        await self.tap("✅ ساخت نود")
        self.assertEqual(self.panel.writes, [])
        await self.tap("📍 نشانی")
        await self.answer("✏️ نام", "NL")
        await self.answer("✏️ آدرس", "192.0.2.9")
        await self.tap("⬅️", "🔌 اتصال", "🔁 هسته", "⬅️", "🔑 کلید")
        await self.answer("کلید API نود", "typed-secret-key")
        await self.answer("گواهی", "-----BEGIN CERTIFICATE-----")
        self.assertNotIn("typed-secret-key", "\n".join(message.text for message in self.chat.telegram.visible()))
        await self.tap("⬅️", "✅ ساخت نود")
        ((call, sent),) = self.panel.writes
        self.assertEqual((call, sent["name"], sent["address"], sent["core_config_id"], sent["api_key"]),
                         ("create_node", "NL", "192.0.2.9", 2, "typed-secret-key"))


class RoleUserFormTests(BotPgCase):
    async def test_buttons_follow_the_role_and_hidden_forms_are_refused(self) -> None:
        await self.as_representative({"users": {"read": {"scope": 1}}, "nodes": {"read": True}, "groups": GROUPS})
        await self.press("adm:pg:users")
        self.assertIn("adm:pg:search", self.data)
        self.assertNotIn("adm:pg:create", self.data)
        await self.press("adm:pg:u:9")
        self.assertEqual({data for data in self.data if ":9" in data}, {"adm:pg:u:9:link"})
        await self.press("adm:pg:nodes")
        self.assertFalse({"pgf:o:node:0", "adm:pg:nreconall"} & set(self.data))
        await self.press("adm:pg:n:3")
        self.assertEqual({data for data in self.data if data.endswith(":3")}, set())
        for data in ("adm:pg:create", f"{FORM}0", f"{FORM}9", "adm:pg:u:9:edit", "pgf:o:node:0", "adm:pg:ncreate"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.panel.writes, [])

    async def test_a_shop_edits_only_its_own_user(self) -> None:
        await self.as_representative({"users": USERS_ALL, "groups": GROUPS})
        await self.press(f"{FORM}7")
        self.assertEqual(self.alerts, [feedback.ACTION_NOT_ALLOWED])
        await self.press(f"{FORM}9")
        await self.answer("✏️ یادداشت", "mine")
        self.panel.owners[9] = "rival"
        await self.tap("✅ ذخیره")
        self.assertEqual((self.panel.writes, self.alerts[-1]), ([], feedback.ACTION_NOT_ALLOWED))

    async def test_a_shop_is_offered_only_its_templates_and_groups(self) -> None:
        await self.as_representative({"users": USERS_ALL, "groups": GROUPS, "templates": GROUPS})
        await self.press("adm:pg:create")
        self.assertIn("ماهانه", self.text)
        self.assertNotIn("سالانه", self.text)

    async def test_a_shop_creates_with_its_own_panel_account(self) -> None:
        await self.as_representative({"users": USERS_ALL, "groups": GROUPS, "templates": GROUPS})
        await self.press("adm:pg:create")
        await self.answer("✏️ نام کاربری", "shop_01")
        await self.tap("✅ ساخت کاربر")
        ((call, sent),) = self.panel.writes
        self.assertEqual((call, sent["username"], sent["user_template_id"]), ("create_from_template", "shop_01", 4))

    async def test_a_role_that_only_creates_finds_the_button_in_the_menu(self) -> None:
        await self.as_representative({"users": {"create": True}, "groups": GROUPS})
        await self.press("nv:adm:pg")
        self.assertIn("adm:pg:create", self.data)
        self.assertNotIn("adm:pg:users", self.data)

    async def test_a_template_only_role_cannot_create_its_own_way(self) -> None:
        await self.as_representative({"users": USERS_ALL, "groups": GROUPS, "templates": GROUPS})
        self.start("app.bot.pg_user_form.must_use_template", lambda _staff: True)
        await self.press("adm:pg:create")
        self.assertNotIn("نوع ساخت", self.text)
