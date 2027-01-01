"""A PasarGuard admin is created and deleted from the bot with the web page's checks, once, and is logged."""

from __future__ import annotations

from sqlalchemy import update

from app.db.models import ResellerProfile
from app.services.pg_action_errors import PANEL_SILENT
from tests.bot_pg_case import BotPgCase
from tests.pg_role_panel import GB

PASSWORD = "Str0ng#Pass!w7rd"


class AdminLifecycleTests(BotPgCase):
    async def fill(self, *, username: str = "newadmin", password: str = PASSWORD) -> None:
        await self.press("pgf:o:adm:0")
        await self.answer("✏️ نام کاربری", username)
        await self.answer("✏️ رمز", password)

    async def test_an_admin_is_created_with_the_chosen_role_and_the_password_leaves_the_chat(self) -> None:
        await self.as_owner()
        await self.press("adm:pg:admins")
        self.assertIn("pgf:o:adm:0", self.data)
        await self.fill()
        await self.answer("✏️ سقف حجم", "2")
        await self.tap("✅ ساخت ادمین")
        self.assertEqual(self.panel.writes, [])
        self.assertIn("نقش", self.alerts[-1])
        await self.tap("🔁 نقش")
        await self.tap("✅ ساخت ادمین")
        ((_call, sent),) = self.panel.writes
        self.assertEqual((sent["username"], sent["password"], sent["data_limit"]), ("newadmin", PASSWORD, 2 * GB))
        self.assertTrue(sent["role_id"])
        self.assertNotIn(PASSWORD, "\n".join(message.text for message in self.chat.telegram.visible()))
        self.assertEqual(await self.logged(), [("pg_admin_create", "newadmin")])

    async def test_a_weak_password_creates_nothing(self) -> None:
        await self.as_owner()
        await self.fill(password="123")
        await self.tap("🔁 نقش")
        await self.tap("✅ ساخت ادمین")
        self.assertEqual(self.panel.writes, [])

    async def test_an_account_without_the_right_sees_no_button_and_is_refused(self) -> None:
        role = {"id": 9, "name": "helper", "is_owner": False,
                "permissions": {"admins": {"read": {"scope": 2}, "update": True}}}
        await self.as_owner(role)
        await self.press("adm:pg:admins")
        self.assertNotIn("pgf:o:adm:0", self.data)
        for data in ("pgf:o:adm:0", "pgx:ad:2"):
            await self.press(data)
            self.assertEqual(len(self.alerts), 1, data)
        self.assertEqual(self.panel.writes, [])

    async def test_a_delete_needs_a_reason_and_is_logged(self) -> None:
        await self.as_owner()
        await self.press("pgx:a:2")
        self.assertIn("pgx:ad:2", self.data)
        await self.press("pgx:ad:2")
        self.assertEqual(self.panel.writes, [])
        await self.chat.type("left the team")
        await self.tap("✅")
        self.assertEqual(self.panel.writes, [("delete_admin", "ali")])
        self.assertEqual(await self.logged(), [("pg_admin_delete", "ali: left the team")])

    async def test_an_admins_users_go_to_the_chosen_admin_with_its_deletion(self) -> None:
        await self.as_owner()
        self.panel.version = "6.0.0"
        await self.press("pgx:a:2")
        self.assertIn("pgx:ah:2", self.data)
        await self.press("pgx:ah:2")
        self.assertEqual([data for data in self.data if data.startswith("pgx:ht:")], ["pgx:ht:2:1"])
        await self.press("pgx:ht:2:1")
        for named in ("«ali»", "«root»", "برگشت ندارد"):
            self.assertIn(named, self.text)
        self.assertEqual(self.panel.writes, [])
        await self.chat.type("left the team")
        await self.tap("✅")
        self.assertEqual(self.panel.writes, [("delete_and_move", "ali", 1)])
        self.assertEqual(await self.logged(), [("pg_admin_delete", "ali ← 1 کاربر به root: left the team")])

    async def test_an_older_panel_or_an_unlisted_target_deletes_nothing(self) -> None:
        await self.as_owner()
        await self.press("pgx:ah:2")
        self.assertIn("۶", self.alerts[-1])
        self.panel.version = "6.0.0"
        for data in ("pgx:ht:2:2", "pgx:ht:2:99", "pgx:ht:1:2"):
            await self.press(data)
            self.assertEqual(len(self.alerts), 1, data)
        self.assertEqual(self.panel.writes, [])

    async def test_the_connected_account_and_a_shops_admin_are_never_deleted(self) -> None:
        await self.as_owner()
        await self.press("pgx:ad:1")
        self.assertEqual(len(self.alerts), 1)
        await self.add_shop()
        async with self.chat.Session() as session:
            await session.execute(update(ResellerProfile).values(pg_admin_username="ali"))
            await session.commit()
        await self.press("pgx:ad:2")
        self.assertIn("نماینده", self.alerts[-1])
        self.assertEqual(self.panel.writes, [])

    async def test_a_lost_answer_is_not_logged_as_deleted(self) -> None:
        await self.as_owner()
        self.panel.silent = {"delete_admin"}
        await self.press("pgx:ad:2")
        await self.chat.type("left the team")
        await self.tap("✅")
        self.assertIn(PANEL_SILENT, self.text)
        self.assertEqual(await self.logged(), [])
