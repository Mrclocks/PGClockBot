"""PasarGuard screens of the bot: buttons follow the role, every tap is checked again, actions need a reason."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

from sqlalchemy import select, update

from app.db.models import PgBulkJob
from app.services import bot_feedback_texts as feedback
from app.services import pg_bulk_jobs as jobs
from app.services.pg_action_errors import PANEL_SILENT
from tests.bot_pg_case import DEVICE, NODE, BotPgCase


class OwnerScreenTests(BotPgCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await self.as_owner()

    async def give_reason(self, reason: str = "asked by phone") -> None:
        await self.chat.type(reason)
        await self.tap("✅ ادامه")

    async def test_each_new_setting_is_reached_from_the_menus(self) -> None:
        for screen, expected in (
            ("adm:pg:u:7", {"pgx:u:7"}), ("pgx:u:7", {"pgx:d:7", "pgx:uu:7", "pgf:o:note:7", "pgf:o:own:7"}),
            ("adm:pg:n:3", {"pgf:o:node:3", "pgx:nu:3"}), ("adm:pg:hosts", {"pgf:o:host:0"}),
            ("adm:pg:h:5", {"pgf:o:host:5"}), ("adm:pg:template", {"pgf:o:tpl:0", "pgf:o:tpl:4"}),
            ("adm:pg:group", {"pgf:o:grp:0", "pgf:o:grp:1"}), ("adm:pg:users", {"pgf:o:filt:0", "pgx:bulk"}),
            ("adm:pg:admins", {"pgx:as:0", "pgx:roles"}), ("pgx:a:2", {"pgf:o:adm:2", "pgx:ar:2", "pgx:au:2"}),
            ("pgx:roles", {"pgf:o:role:0", "pgx:r:5"}), ("pgx:r:5", {"pgf:o:role:5", "pgx:rd:5"}),
        ):
            with self.subTest(screen=screen):
                await self.press(screen)
                self.assertLessEqual(expected, set(self.data))

    async def test_devices_are_escaped_and_one_is_removed_with_a_reason(self) -> None:
        await self.press("pgx:d:7")
        self.assertIn("&lt;b&gt;Pixel", self.text)
        self.assertNotIn(DEVICE["hwid"], self.text)
        await self.tap("🗑")
        self.assertEqual(self.panel.writes, [])
        await self.give_reason()
        self.assertEqual(self.panel.writes, [("delete_device", 7, DEVICE["hwid"])])
        self.assertEqual(await self.logged(), [("pg_device_delete", "asked by phone")])

    async def test_all_devices_are_removed_once_per_reason(self) -> None:
        await self.press("pgx:dr:7")
        await self.give_reason()
        self.assertEqual(self.panel.writes, [("reset_devices", 7)])
        await self.press("pgx:dr:7")
        self.assertEqual(len(self.panel.writes), 1)

    async def test_a_lost_answer_says_so_and_is_not_logged_as_done(self) -> None:
        self.panel.silent = {"reset_devices", "get_user_usage"}
        await self.press("pgx:dr:7")
        await self.give_reason()
        self.assertIn(PANEL_SILENT, self.text)
        self.assertEqual(await self.logged(), [])
        await self.press("pgx:uu:7")
        self.assertEqual(self.alerts, [PANEL_SILENT])

    async def test_usage_shows_the_totals_without_the_node_key(self) -> None:
        for data in ("pgx:uu:7", "pgx:nu:3", "pgx:au:2"):
            await self.press(data)
            self.assertIn("۳۰ روز: <b>۳ گیگ</b>", self.text)
            self.assertNotIn(NODE["api_key"], self.text)

    async def test_an_admins_usage_is_reset_with_a_reason(self) -> None:
        await self.press("pgx:ar:2")
        await self.give_reason()
        self.assertEqual(self.panel.writes, [("reset_admin", "ali")])
        self.assertEqual(await self.logged(), [("pg_admin_reset_usage", "asked by phone")])

    async def test_the_connected_account_itself_is_not_edited(self) -> None:
        await self.press("pgx:a:1")
        self.assertFalse({"pgf:o:adm:1", "pgx:ar:1"} & set(self.data))
        for data in ("pgf:o:adm:1", "pgx:ar:1"):
            await self.press(data)
            self.assertEqual(len(self.alerts), 1)

    async def test_a_role_is_deleted_with_a_reason_unless_it_is_in_use_or_built_in(self) -> None:
        await self.press("pgx:rd:5")
        await self.give_reason("not needed")
        self.assertEqual(self.panel.writes, [("delete", 5)])
        self.assertEqual(await self.logged(), [("pg_role_delete", "نماینده: not needed")])
        await self.press("pgx:r:3")
        self.assertNotIn("pgx:rd:3", self.data)
        await self.press("pgx:rd:3")
        await self.give_reason()
        self.assertEqual(len(self.panel.writes), 1)

    async def draft(self) -> PgBulkJob:
        await self.press("pgf:o:bulk:0")
        await self.tap("✏️ تغییر")
        await self.answer("✏️ تعداد روز", "3")
        await self.tap("⬅️", "🔎 بررسی", "🔎 بررسی و اجرا")
        return await self.job()

    async def job(self) -> PgBulkJob:
        async with self.chat.Session() as session:
            return await session.scalar(select(PgBulkJob).order_by(PgBulkJob.id.desc()).limit(1))

    async def test_a_bulk_change_is_reviewed_started_once_and_stopped(self) -> None:
        draft = await self.draft()
        self.assertEqual((draft.status, draft.total), (jobs.DRAFT, 3))
        await self.tap("✅ اجرا")
        self.assertEqual((await self.job()).status, jobs.DRAFT)
        await self.give_reason("outage gift")
        self.assertEqual((await self.job()).status, jobs.LISTING)
        await self.press(f"pgx:bs:{draft.id}")
        self.assertEqual(self.alerts, [jobs.DRAFT_GONE])
        self.assertEqual([action for action, _reason in await self.logged()], ["pg_users_bulk_change"])
        await self.press("pgx:bulk")
        await self.tap("⏹ توقف")
        self.assertEqual((await self.job()).status, jobs.STOPPED)

    async def test_a_reviewed_bulk_change_can_be_thrown_away(self) -> None:
        await self.draft()
        await self.tap("✏️ تغییر انتخاب‌ها")
        self.assertIn("pgf:o:bulk:0", self.data)
        self.assertIsNone(await self.job())

    async def test_a_web_draft_that_reaches_shops_is_not_started_from_the_bot(self) -> None:
        draft = await self.draft()
        await self.add_shop(bot_token="1:shop")
        for admin in (None, "ShopAdmin"):
            async with self.chat.Session() as session:
                await session.execute(update(PgBulkJob).values(filter_admin=admin))
                await session.commit()
            await self.press(f"pgx:bs:{draft.id}")
            self.assertIn("نماینده", self.alerts[-1])
        self.assertEqual((await self.job()).status, jobs.DRAFT)

    async def test_a_user_of_a_shop_with_its_own_bot_is_out_of_reach(self) -> None:
        await self.add_shop(bot_token="1:shop")
        for data in ("pgx:u:9", "pgx:d:9", "pgx:uu:9", "pgx:dr:9", "pgx:dd:9:11", "pgf:o:note:9", "pgf:o:own:9"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(self.alerts, [feedback.ACTION_NOT_ALLOWED])

    async def test_a_long_group_list_fits_one_message_and_says_it_is_cut(self) -> None:
        groups = [{"id": number, "name": "g" * 64} for number in range(1000, 1070)]
        self.start("app.bot.handlers.admin_pg_users.list_scoped_pg_catalog", AsyncMock(return_value=groups))
        await self.press("adm:pg:group")
        self.assertLessEqual(len(self.text), 4096)
        self.assertIn("فقط ۶۰ مورد اول", self.text)

    async def test_made_up_numbers_are_refused(self) -> None:
        for data in ("pgx:u:x", "pgx:d:-1", "pgx:dd:7:abc", "pgx:a:", "pgx:r:99999999999"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(self.alerts, [feedback.INVALID])

    async def test_no_button_is_longer_than_telegram_allows(self) -> None:
        for data in ("pgf:o:role:5", "pgx:d:7", "pgf:o:host:5"):
            await self.press(data)
            self.assertLessEqual(max(len(item.encode()) for item in self.data), 64, json.dumps(self.data))


class RepresentativeScreenTests(BotPgCase):
    async def test_only_allowed_buttons_show_and_hidden_ones_are_refused(self) -> None:
        await self.as_representative({"users": {"read": {"scope": 1}}, "nodes": {"read": True}, "hosts": {"read": True},
                                      "groups": {"read": True}, "templates": {"read": True}})
        await self.press("pgx:u:9")
        self.assertIn("pgx:uu:9", self.data)
        self.assertFalse({"pgx:d:9", "pgf:o:note:9", "pgf:o:own:9"} & set(self.data))
        for screen in ("adm:pg:n:3", "adm:pg:h:5", "adm:pg:hosts", "adm:pg:group", "adm:pg:template"):
            await self.press(screen)
            self.assertFalse([data for data in self.data if data.startswith(("pgf:", "pgx:nu"))], screen)
        for data in ("pgx:d:9", "pgx:dd:9:11", "pgx:dr:9", "pgx:nu:3", "pgx:as:0", "pgx:a:2", "pgx:ar:2", "pgx:au:2",
                     "pgx:roles", "pgx:rd:5", "pgx:bulk", "pgx:bs:1", "pgx:bx:1", "pgx:bd:1"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(len(self.alerts), 1)
        self.assertEqual(self.panel.writes, [])

    async def test_seeing_devices_does_not_allow_removing_them(self) -> None:
        await self.as_representative({"users": {"read": {"scope": 1}}, "hwids": {"read": True}})
        await self.press("pgx:d:9")
        self.assertIn("Pixel", self.text)
        self.assertFalse([data for data in self.data if data.startswith(("pgx:dd", "pgx:dr"))])
        await self.press("pgx:dr:9")
        self.assertEqual(self.alerts, [feedback.ACTION_NOT_ALLOWED])

    async def test_another_admins_user_is_refused_on_every_screen(self) -> None:
        await self.as_representative({"users": {"read": {"scope": 1}, "update": {"scope": 1}},
                                      "hwids": {"read": True, "delete": True}})
        for data in ("pgx:u:7", "pgx:d:7", "pgx:uu:7", "pgx:dd:7:11", "pgx:dr:7"):
            with self.subTest(data=data):
                await self.press(data)
                self.assertEqual(self.alerts, [feedback.ACTION_NOT_ALLOWED])
        self.assertEqual(self.panel.writes, [])

    async def test_a_user_lost_between_the_reason_and_the_action_is_not_touched(self) -> None:
        await self.as_representative({"users": {"read": {"scope": 1}}, "hwids": {"read": True, "delete": True}})
        await self.press("pgx:dr:9")
        await self.chat.type("asked by phone")
        self.panel.owners[9] = "rival"
        await self.tap("✅ ادامه")
        self.assertEqual(self.panel.writes, [])
