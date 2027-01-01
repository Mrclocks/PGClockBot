"""Ready texts and the test send of the writing bar: whose they are, what is refused, and that nothing leaks."""

from __future__ import annotations

import importlib.util
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import httpx
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.message_text_pages import register_message_text_pages
from app.db.models import Base, BotUser, MessageTextPreset, ResellerProfile
from app.services import message_text_presets
from tests.postgres_support import scoped_async_engine, scoped_sync_engine

SHOP_A, SHOP_B = 20, 30
OWNER = {"role": "admin", "org_principal_id": 1, "org_depth": 0, "username": "owner"}
ROOT = Path(__file__).resolve().parents[1]


def shop_staff(shop_id: int, permissions: str) -> dict:
    return {"role": "reseller", "bot_user_id": shop_id, "username": "s", "permissions": permissions.split(",")}


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id, body, **_options):
        self.sent.append((chat_id, body))


class MessageTextCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        async with self.Session() as session:
            session.add_all(
                BotUser(id=shop, telegram_id=9000 + shop, referral_code=f"shop{shop}", role="reseller")
                for shop in (SHOP_A, SHOP_B)
            )
            await session.flush()
            session.add_all(
                ResellerProfile(user_id=shop, web_permissions="broadcast") for shop in (SHOP_A, SHOP_B)
            )
            await session.commit()
        self.staff = shop_staff(SHOP_A, "broadcast,shop_settings")
        self.bot = FakeBot()

        @asynccontextmanager
        async def open_bot(_session, _shop_id):
            yield self.bot

        for patcher in (
            patch("app.services.broadcast_test_send.get_settings", return_value=NS(admin_ids=[7001])),
            patch("app.services.broadcast_test_send.tenant_bot", open_bot),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        app = FastAPI()

        async def get_db():
            async with self.Session() as session:
                yield session

        register_message_text_pages(app, require_staff=lambda: self.staff, get_db=get_db)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        await self.engine.dispose()

    async def save(self, name: str, text: str) -> httpx.Response:
        return await self.client.post("/message-texts", data={"name": name, "text": text})

    async def names(self) -> list[str]:
        return [item["name"] for item in (await self.client.get("/message-texts")).json()["items"]]

    async def send(self, key: str, text: str) -> httpx.Response:
        return await self.client.post("/message-texts/test", data={"key": key, "text": text})


class ReadyTextTests(MessageTextCase):
    async def test_a_text_keeps_its_tags_and_a_used_name_replaces_it(self) -> None:
        await self.save("  حراج  ", "<b>اول</b>")
        saved = (await self.save("حراج", "<b>{user_name}</b> 1 < 2")).json()["item"]
        self.assertEqual(saved["text"], "<b>{user_name}</b> 1 &lt; 2")
        self.assertEqual(await self.names(), ["حراج"])

    async def test_another_shop_neither_sees_nor_deletes_it(self) -> None:
        item = (await self.save("الف", "متن")).json()["item"]
        for other in (shop_staff(SHOP_B, "broadcast"), OWNER):
            self.staff = other
            self.assertEqual(await self.names(), [])
            self.assertEqual((await self.client.post(f"/message-texts/{item['id']}/delete")).status_code, 404)
        self.staff = shop_staff(SHOP_A, "broadcast")
        self.assertEqual((await self.client.post(f"/message-texts/{item['id']}/delete")).status_code, 200)
        self.assertEqual(await self.names(), [])

    async def test_staff_who_cannot_write_to_customers_are_refused(self) -> None:
        self.staff = shop_staff(SHOP_A, "plans")
        self.assertEqual((await self.client.get("/message-texts")).status_code, 403)
        self.assertEqual((await self.save("x", "y")).status_code, 403)
        self.assertEqual((await self.send("staff_message", "y")).status_code, 403)
        async with self.Session() as session:
            self.assertIsNone(await session.scalar(select(MessageTextPreset)))

    async def test_what_a_message_may_not_hold_is_not_saved(self) -> None:
        for name, text in (
            ("", "x"), ("ن" * 41, "x"), ("الف", " "), ("الف", "<b>"), ("الف", "<b> </b>"),
            ("الف", '<a href="https://e.example">x</a>'), ("الف", "x" * 4001),
        ):
            with self.subTest(name=name[:5], text=text[:20]):
                answer = await self.save(name, text)
                self.assertEqual(answer.status_code, 400)
                self.assertTrue(answer.json()["error"])
        self.assertEqual(await self.names(), [])
        self.assertEqual((await self.save("x", "y" * 70_000)).status_code, 413)

    async def test_a_shop_has_a_bounded_number_of_texts(self) -> None:
        with patch.object(message_text_presets, "PRESETS_PER_SHOP", 2):
            self.assertEqual([(await self.save(name, "x")).status_code for name in "abc"], [200, 200, 400])
            self.assertEqual((await self.save("a", "y")).status_code, 200)


class TestSendTests(MessageTextCase):
    async def test_a_setting_reaches_only_the_sender_with_sample_values(self) -> None:
        answer = await self.send("support_text", "<b>{user_name}</b> سلام")
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(self.bot.sent, [(9000 + SHOP_A, "<b>علی</b> سلام")])
        self.staff = OWNER
        await self.send("welcome_text", "سلام {name}")
        self.assertEqual(self.bot.sent[1:], [(7001, "سلام علی")])

    async def test_a_link_is_sent_from_settings_but_not_to_customers_without_permission(self) -> None:
        link = '<a href="https://e.example">x</a>'
        self.assertEqual((await self.send("support_text", link)).status_code, 200)
        self.assertEqual((await self.send("staff_message", link)).status_code, 400)

    async def test_a_key_that_is_no_message_and_broken_or_empty_texts_send_nothing(self) -> None:
        for key, text in (("BOT_TOKEN", "x"), ("btn_shop", "x"), ("", "x"), ("support_text", "<b>"), ("support_text", " "),
                          ("support_text", "x" * 4097)):
            with self.subTest(key=key, text=text[:10]):
                self.assertEqual((await self.send(key, text)).status_code, 400)
        self.assertEqual(self.bot.sent, [])

    async def test_settings_texts_need_the_settings_permission(self) -> None:
        self.staff = shop_staff(SHOP_A, "broadcast")
        self.assertEqual((await self.send("support_text", "x")).status_code, 403)
        self.assertEqual((await self.send("staff_message", "x")).status_code, 200)


class MessageTextMigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_run_twice_and_a_name_is_used_once_per_shop(self) -> None:
        spec = importlib.util.spec_from_file_location("texts", ROOT / "alembic/versions/0227_message_text_presets.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO message_text_presets (name, text) VALUES ('a', 'x')"))
            migration.upgrade()
            self.assertEqual(conn.execute(sa.text("SELECT shop_key, text FROM message_text_presets")).one(), (0, "x"))
            with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(sa.text("INSERT INTO message_text_presets (name, text) VALUES ('a', 'y')"))
            migration.downgrade()
            migration.downgrade()
            self.assertFalse(sa.inspect(conn).has_table("message_text_presets"))
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
