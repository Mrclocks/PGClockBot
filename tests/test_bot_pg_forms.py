"""PasarGuard settings in the bot: a form changes only what was changed, once, and only for who may change it."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest

from app.services import bot_feedback_texts as feedback
from app.services.pg_action_errors import PANEL_SILENT
from app.services.pg_bulk_jobs import OWNER_ONLY as BULK_OWNER_ONLY
from app.bot.handlers.pg_forms_bot import FORM_CLOSED, TYPED_MAX
from app.bot.pg_forms import FORMS, SECRET_SET
from tests.bot_pg_case import HOST, NODE, BotPgCase
from tests.pg_role_panel import GB, SHOP_ROLE

EVERY_FORM = {"node": 3, "host": 5, "tpl": 4, "grp": 1, "adm": 2, "role": 5, "user": 9, "own": 9, "bulk": 0}


class OwnerFormTests(BotPgCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.as_owner()

    async def test_saving_an_untouched_form_writes_nothing(self) -> None:
        for key, object_id in (("node", 3), ("tpl", 4), ("adm", 2), ("role", 5), ("user", 7)):
            with self.subTest(form=key):
                await self.press(f"pgf:o:{key}:{object_id}")
                await self.tap("✅ ذخیره")
                self.assertIn("چیزی تغییر نکرده بود", self.text)
        self.assertEqual(self.panel.writes, [])

    async def test_a_node_edit_sends_only_the_changed_fields(self) -> None:
        await self.press("pgf:o:node:3")
        await self.tap("🔌 اتصال", "🔁 هسته", "⬅️", "📍 نشانی")
        await self.answer("✏️ نام", "DE-2")
        self.assertIn("DE-2", self.text)
        await self.tap("⬅️", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [("modify_node", 3, {"name": "DE-2", "core_config_id": 6})])

    async def test_a_typed_node_key_is_never_shown_and_leaves_the_chat(self) -> None:
        await self.press("pgf:o:node:3")
        await self.tap("🔑 کلید")
        self.assertNotIn(NODE["api_key"], self.text)
        await self.answer("کلید API نود", "typed-secret-key")
        seen = "\n".join(message.text for message in self.chat.telegram.visible())
        self.assertNotIn("typed-secret-key", seen)
        self.assertIn(SECRET_SET, self.text)
        await self.tap("⬅️", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [("modify_node", 3, {"api_key": "typed-secret-key"})])

    async def _fill_node_without_certificate(self) -> None:
        await self.press("pgf:o:node:0")
        await self.tap("📍 نشانی")
        await self.answer("نام", "NL")
        await self.answer("آدرس", "192.0.2.9")
        await self.tap("⬅️", "🔌 اتصال", "هسته", "⬅️", "🔑 کلید")
        await self.answer("کلید API نود", "typed-secret-key")

    async def test_a_node_without_certificate_is_created_only_where_the_panel_takes_one(self) -> None:
        await self._fill_node_without_certificate()
        await self.tap("⬅️", "✅ ساخت نود")
        self.assertEqual(self.panel.writes, [])

    async def test_a_node_is_trusted_by_its_fingerprint_on_pasarguard_6(self) -> None:
        self.panel.version = "6.0.0"
        await self._fill_node_without_certificate()
        await self.answer("اثر انگشت گواهی", ":".join(["AB"] * 32))
        await self.tap("⬅️", "✅ ساخت نود")
        ((_call, sent),) = self.panel.writes
        self.assertEqual(sent["certificate_sha256"], "ab" * 32)
        self.assertNotIn("server_ca", sent)

    async def test_a_host_edit_keeps_what_the_form_does_not_show(self) -> None:
        await self.press("pgf:o:host:5")
        await self.tap("🔒 امنیت", "📋 ALPN", "⬜ h2", "⬅️", "⬅️", "✅ ذخیره")
        ((_call, host_id, sent),) = self.panel.writes
        self.assertEqual((host_id, sent["alpn"], sent["future_field"], sent["sni"]), (5, ["h2"], {"a": 1}, HOST["sni"]))

    async def test_settings_the_panel_refused_are_erased_only_after_a_yes(self) -> None:
        refused = {**HOST, "invalid_settings": ["final_mask_settings"]}
        self.start("tests.bot_pg_case.BotPanel.get_host", AsyncMock(return_value=refused))
        self.start("tests.bot_pg_case.BotPanel.get_hosts", AsyncMock(return_value=[refused]))
        await self.press("pgf:o:host:5")
        self.assertIn("FinalMask", self.text)
        await self.tap("✅ ذخیره")
        self.assertEqual(self.panel.writes, [])
        await self.tap("⚠️ تنظیم‌های نامعتبر", "پاک شدن", "⬅️", "✅ ذخیره")
        self.assertEqual([call[:2] for call in self.panel.writes], [("modify_host", 5)])

    async def test_a_host_is_created_on_a_chosen_inbound(self) -> None:
        await self.press("pgf:o:host:0")
        await self.tap("✅ ساخت هاست")
        self.assertEqual(self.panel.writes, [])
        await self.tap("🏷 مشخصات")
        await self.answer("✏️ عنوان", "NL")
        await self.answer("✏️ آدرس‌ها", "nl.example")
        await self.tap("🔁 اینباند", "⬅️", "✅ ساخت هاست")
        ((_call, sent),) = self.panel.writes
        self.assertEqual((sent["remark"], sent["address"], sent["inbound_tag"]), ("NL", ["nl.example"], "vless"))

    async def test_a_template_keeps_a_group_the_account_does_not_see(self) -> None:
        await self.press("pgf:o:tpl:4")
        await self.tap("🏷 مشخصات", "📋 گروه‌ها", "⬜ <b>دو</b>", "⬅️", "⬅️", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [("modify_template", 4, {"group_ids": [1, 2, 77]})])

    async def test_an_unlimited_value_is_one_tap(self) -> None:
        await self.press("pgf:o:tpl:4")
        await self.tap("📦 حجم", "✏️ حجم", "نامحدود", "⬅️", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [("modify_template", 4, {"data_limit": 0})])

    async def test_a_group_is_created_with_its_inbounds(self) -> None:
        await self.press("pgf:o:grp:0")
        await self.answer("✏️ نام", "VIP")
        await self.tap("✅ ساخت گروه")
        self.assertEqual(self.panel.writes, [])
        await self.tap("📋 اینباندها", "⬜ trojan", "⬅️", "✅ ساخت گروه")
        self.assertEqual(self.panel.writes, [("create_group", {"name": "VIP", "inbound_tags": ["trojan"]})])

    async def test_an_admin_edit_is_logged(self) -> None:
        await self.press("pgf:o:adm:2")
        await self.answer("✏️ سقف حجم", "۲")
        await self.tap("✅ فعال", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [("modify_admin", "ali", {"data_limit": 2 * GB, "status": "disabled"})])
        self.assertEqual(await self.logged(), [("pg_admin_edit", "ali: سقف حجم، وضعیت")])

    async def test_a_role_edit_changes_only_the_chosen_grant(self) -> None:
        await self.press("pgf:o:role:5")
        await self.tap("🔓 نودها", "دیدن آمار نود", "⬅️", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [("edit", 5, {"permissions": {**SHOP_ROLE["permissions"], "nodes": {"stats": True}}})])
        self.assertEqual([action for action, _reason in await self.logged()], ["pg_role_edit"])

    async def test_a_role_changed_meanwhile_is_not_overwritten(self) -> None:
        await self.press("pgf:o:role:5")
        self.panel.roles[5] = {**SHOP_ROLE, "limits": {"max_users": 3}}
        await self.tap("🔓 نودها", "دیدن آمار نود", "⬅️", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [])
        self.assertIn("تغییر کرده است", self.alerts[-1])

    async def test_an_owner_change_needs_a_reason_and_leaves_shops_out(self) -> None:
        await self.add_shop()
        await self.press("pgf:o:own:7")
        await self.tap("🔁 مالک تازه")
        self.assertIn("ali", self.text)
        await self.tap("✅ تغییر مالک")
        self.assertEqual(self.panel.writes, [])
        await self.answer("✏️ علت", "moved to ali")
        await self.tap("✅ تغییر مالک")
        self.assertEqual(self.panel.writes, [("set_owner", 7, "ali")])
        self.assertEqual(await self.logged(), [("pg_owner_change", "moved to ali")])
        await self.press("pgf:o:own:9")
        self.assertIn("نماینده", self.alerts[-1])

    async def test_the_list_is_filtered_and_cleared(self) -> None:
        await self.press("pgf:o:filt:0")
        await self.tap("📋 وضعیت", "فعال", "🔁 عضو گروه", "✅ اعمال فیلتر", "👥 دیدن فهرست")
        self.assertEqual((self.panel.last_query["status"], self.panel.last_query["group"]), ("active", 1))
        self.assertIn("فیلتر: فعال، گروه #1", self.text)
        await self.tap("🧹 پاک کردن")
        self.assertNotIn("status", self.panel.last_query)

    async def test_a_refused_value_keeps_the_form_open(self) -> None:
        await self.press("pgf:o:node:3")
        await self.tap("📍 نشانی")
        await self.answer("✏️ پورت نود", "99999")
        await self.tap("⬅️", "✅ ذخیره")
        self.assertIn("پورت", self.alerts[-1])
        await self.tap("📍 نشانی")
        await self.answer("✏️ پورت نود", "7000")
        await self.tap("⬅️", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [("modify_node", 3, {"port": 7000})])

    async def test_a_lost_answer_closes_the_form_so_it_is_not_sent_twice(self) -> None:
        self.panel.silent = {"modify_node"}
        await self.press("pgf:o:node:3")
        save = next(data for data in self.data if data.endswith(":ok"))
        await self.tap("📍 نشانی")
        await self.answer("✏️ نام", "X")
        await self.tap("⬅️", "✅ ذخیره")
        self.assertIn(PANEL_SILENT, self.text)
        await self.press(save)
        self.assertEqual(len(self.panel.writes), 1)
        self.assertEqual(self.alerts, [FORM_CLOSED])

    async def test_a_slow_panel_still_ends_in_a_message_when_telegram_no_longer_takes_the_tap(self) -> None:
        """The panel's timeout is longer than Telegram keeps a tap open."""
        self.panel.silent = {"modify_node"}
        await self.press("pgf:o:node:3")
        await self.tap("🔌 اتصال", "🔁 هسته", "⬅️")
        late = AsyncMock(side_effect=TelegramBadRequest(method=None, message="Bad Request: query is too old"))
        with patch("aiogram.types.CallbackQuery.answer", late):
            await self.tap("✅ ذخیره")
            self.assertIn(PANEL_SILENT, self.text)
            await self.press("pgf:o:host:0")
            await self.tap("✅ ساخت هاست")
        self.assertEqual(len(self.panel.writes), 1)
        self.assertNotIn("هاست ساخته شد", self.text)
        self.assertNotIn("ساخت هاست", self.text, "the refusal is sent as a message under the form")

    async def test_a_refused_secret_also_leaves_the_chat(self) -> None:
        await self.press("pgf:o:node:3")
        await self.tap("🔑 کلید")
        await self.answer("گواهی سرور", "k" * (TYPED_MAX + 1))
        self.assertNotIn("kkkk", "".join(message.text for message in self.chat.telegram.visible()))
        await self.chat.type("short-secret")
        await self.tap("⬅️", "✅ ذخیره")
        self.assertEqual(self.panel.writes, [("modify_node", 3, {"server_ca": "short-secret"})])

    async def test_a_command_typed_into_a_field_is_not_its_value(self) -> None:
        await self.press("pgf:o:node:3")
        await self.tap("📍 نشانی", "✏️ نام")
        await self.chat.type("/start")
        self.assertNotIn("ویرایش نود", self.text)
        self.assertEqual(self.panel.writes, [])

    async def test_a_button_of_an_older_form_does_nothing(self) -> None:
        await self.press("pgf:o:node:3")
        older = next(data for data in self.data if data.endswith(":ok"))
        await self.press("pgf:o:host:5")
        await self.press(older)
        self.assertEqual((self.alerts, self.panel.writes), ([FORM_CLOSED], []))

    async def test_made_up_button_data_is_refused(self) -> None:
        await self.press("pgf:o:node:3")
        token = next(data for data in self.data if data.endswith(":ok")).split(":")[1]
        for data in ("pgf:o:node:x", "pgf:o:none:1", f"pgf:{token}:s:99", f"pgf:{token}:t:0:99", f"pgf:{token}:c:0:0:0",
                     f"pgf:{token}:p:9:9:9", f"pgf:{token}:z", f"pgf:{token}:s:-1", f"pgf:{token}"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.panel.writes, [])


class AccessTests(BotPgCase):
    async def test_every_form_refuses_a_role_without_its_permission(self) -> None:
        await self.as_representative({"users": {"read": {"scope": 1}}, "nodes": {"read": True}, "hosts": {"read": True},
                                      "templates": {"read": True}, "groups": {"read": True}})
        self.assertEqual(set(EVERY_FORM) | {"filt"}, set(FORMS))
        for key, object_id in EVERY_FORM.items():
            with self.subTest(form=key):
                await self.press(f"pgf:o:{key}:{object_id}")
                self.assertEqual(len(self.alerts), 1)
                self.assertFalse([data for data in self.data if data.endswith(":ok")])
        self.assertEqual(self.panel.writes, [])

    async def test_owner_forms_stay_closed_however_much_a_shop_role_allows(self) -> None:
        everything = {name: dict.fromkeys(("read", "create", "update", "delete", "set_owner"), True)
                      for name in ("users", "admins", "admin_roles")}
        await self.as_representative(everything)
        for key, object_id in (("adm", 2), ("role", 5), ("role", 0), ("bulk", 0), ("own", 9)):
            with self.subTest(form=key):
                await self.press(f"pgf:o:{key}:{object_id}")
                self.assertEqual(len(self.alerts), 1)

    async def test_a_shop_edits_the_note_of_its_own_user_only(self) -> None:
        await self.as_representative({"users": {"read": {"scope": 1}, "update": {"scope": 1}}})
        await self.press("pgf:o:user:7")
        self.assertEqual(self.alerts, [feedback.ACTION_NOT_ALLOWED])
        await self.press("pgf:o:user:9")
        await self.answer("✏️ یادداشت", "mine")
        # The user moved to another admin while the form was open.
        self.panel.owners[9] = "rival"
        await self.tap("✅ ذخیره")
        self.assertEqual(self.panel.writes, [])
        self.panel.owners[9] = "shopadmin"
        await self.tap("✅ ذخیره")
        self.assertEqual([call[:2] for call in self.panel.writes], [("modify_user", 9)])

    async def test_a_shop_filter_offers_no_admins(self) -> None:
        await self.as_representative({"users": {"read": {"scope": 1}}})
        await self.press("pgf:o:filt:0")
        self.assertIn("وضعیت", self.text)
        self.assertNotIn("ادمین", self.text)

    async def test_a_panel_account_that_is_not_the_owner_changes_no_role_and_starts_no_bulk(self) -> None:
        await self.as_owner({"id": 9, "name": "support", "is_owner": False, "permissions": {
            "admins": {"read": True, "update": True}, "users": {"read": True, "update": True},
            "admin_roles": {"read": True, "update": True, "create": True}}})
        for data in ("pgf:o:role:5", "pgf:o:role:0", "pgf:o:bulk:0", "pgx:roles", "pgx:bulk"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(self.alerts, [feedback.SYSTEM_OWNER_REQUIRED])
        await self.press("nv:adm:pg")
        self.assertIn("adm:pg:admins", self.data)
        self.assertNotIn("pgx:roles", self.data)
        # Of the panel's admins it sees itself, not those nobody here manages.
        await self.press("adm:pg:admins")
        self.assertEqual([data for data in self.data if data.startswith("pgx:a:")], ["pgx:a:1"])

    async def test_a_customer_opens_nothing(self) -> None:
        await self.as_representative({})
        self.chat.telegram_id = self.chat.telegram.chat_id = 5
        self.chat.person = self.chat.person.model_copy(update={"id": 5})
        for data in ("pgf:o:node:3", "pgf:o:filt:0", "pgx:u:9", "pgx:as:0", "pgx:bulk"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertNotIn(":ok", "".join(self.data))
                self.assertEqual(self.panel.writes, [])


class ShopBulkTests(BotPgCase):
    async def test_a_bulk_change_needs_an_admin_that_is_not_a_shops(self) -> None:
        await self.as_owner()
        await self.add_shop(bot_token="1:shop")
        await self.press("pgf:o:bulk:0")
        await self.tap("✏️ تغییر")
        await self.answer("✏️ تعداد روز", "3")
        await self.tap("⬅️", "🔎 بررسی")
        self.assertIn("ادمین مالک", self.alerts[-1])
        await self.tap("👥 کدام", "📋 ادمین مالک")
        self.assertNotIn("shopadmin", str([m.buttons() for m in self.chat.telegram.visible()]))
        await self.tap("ali", "⬅️", "🔎 بررسی")
        self.assertIn("هنوز چیزی تغییر نکرده است", self.text)
        self.assertNotIn(BULK_OWNER_ONLY, self.alerts)
