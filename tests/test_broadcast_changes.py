"""Editing a sent group message or taking it back: whose chats, what is refused, repeats, failures and the worker."""

from __future__ import annotations

import importlib.util
import unittest
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import httpx
import sqlalchemy as sa
from aiogram.exceptions import TelegramNetworkError, TelegramRetryAfter
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from sqlalchemy import select, update

from app.api.broadcast_detail_pages import register_broadcast_detail_routes
from app.api.broadcast_pages import BroadcastPage
from app.db.models import BroadcastChange, BroadcastLog, BroadcastMessage
from app.services import broadcast_changes as changes
from app.services.broadcast import clear_broadcast_history, delete_broadcast_log
from app.services.broadcast_queue import cancel_broadcast, process_broadcast_batch, queue_broadcast
from app.services.message_buttons import ButtonInput, broadcast_buttons
from app.services.shop_broadcast import new_shop_request_key, queue_shop_broadcast
from tests.postgres_support import scoped_sync_engine
from tests.test_broadcast_failures import SHOP_A, SHOP_B, FailureCase, bad_request, forbidden

ROOT = Path(__file__).resolve().parents[1]


class ChatBot:
    """Delivers with a message id, and records what is done to those messages."""

    def __init__(self) -> None:
        self.chats: dict[tuple[int, int], dict] = {}
        self.behaviour: dict[int, Exception] = {}
        self.calls: list[tuple[str, int]] = []

    async def send_message(self, chat_id, body, parse_mode=None, reply_markup=None):
        message_id = 500 + len(self.chats)
        self.chats[chat_id, message_id] = {"text": body, "markup": reply_markup}
        return NS(message_id=message_id)

    def _call(self, name: str, chat_id: int) -> None:
        self.calls.append((name, chat_id))
        if chat_id in self.behaviour:
            raise self.behaviour[chat_id]

    async def delete_message(self, chat_id, message_id):
        self._call("delete", chat_id)
        if self.chats.pop((chat_id, message_id), None) is None:
            raise bad_request("Bad Request: message to delete not found")

    async def edit_message_text(self, chat_id, message_id, text, parse_mode, reply_markup):
        self._call("edit", chat_id)
        self.chats[chat_id, message_id] = {"text": text, "markup": reply_markup}

    def texts(self) -> set[str]:
        return {chat["text"] for chat in self.chats.values()}


class ChangeCase(FailureCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        self.bot = ChatBot()

    async def shop_broadcast(self, text: str = "سلام") -> BroadcastLog:
        log = await queue_shop_broadcast(
            self.session, shop_id=SHOP_A, text=text, created_by="a", request_key=new_shop_request_key()
        )
        await self.run_all(log.id)
        return log

    async def take_back(self, log_id: int, shop_id: int | None = None) -> BroadcastChange:
        return await changes.queue_delete(self.session, log_id, shop_id=shop_id, created_by="x")

    async def edit(self, log_id: int, text: str, shop_id: int | None = None) -> BroadcastChange:
        return await changes.queue_edit(self.session, log_id, shop_id=shop_id, text=text, created_by="x")

    async def work(self) -> None:
        @asynccontextmanager
        async def tenant_bot(_session, _shop_id):
            yield self.bot

        with patch.object(changes, "tenant_bot", tenant_bot), patch.object(changes, "SEND_DELAY_SECONDS", 0):
            await changes.run_change_worker(self.Session, self.bot)

    async def state(self, change_id: int) -> tuple[str, int, int]:
        row = await self.session.scalar(
            select(BroadcastChange).where(BroadcastChange.id == change_id).execution_options(populate_existing=True)
        )
        return row.status, row.ok_count, row.fail_count


class TakeBackTests(ChangeCase):
    async def test_the_message_leaves_every_chat_and_a_repeat_has_nothing_to_do(self) -> None:
        log, other = await self.platform_broadcast(), await self.platform_broadcast("دیگری")
        reached = len(self.bot.chats) // 2
        change = await self.take_back(log.id)
        self.assertEqual((await self.take_back(log.id)).id, change.id)
        await self.work()
        self.assertEqual(await self.state(change.id), ("done", reached, 0))
        self.assertEqual(self.bot.texts(), {"دیگری"})
        with self.assertRaisesRegex(ValueError, changes.NOTHING_LEFT):
            await self.take_back(log.id)
        await self.session.rollback()
        await self.session.refresh(other)
        await self.session.refresh(log)
        self.assertEqual(await changes.reachable_counts(self.session, [log, other]), {other.id: reached})

    async def test_a_message_being_sent_must_be_stopped_first_and_then_leaves_the_chats_it_reached(self) -> None:
        log = await queue_broadcast(self.session, text="hi", audience="users", created_by="owner")
        async with self.Session() as session:
            await process_broadcast_batch(session, log.id, self.bot, batch_size=1, delay=0)
        with self.assertRaisesRegex(ValueError, changes.STILL_SENDING):
            await self.take_back(log.id)
        await cancel_broadcast(self.session, log.id)
        await self.take_back(log.id)
        await self.work()
        self.assertEqual(self.bot.chats, {})

    async def test_a_send_that_was_stopped_midway_keeps_the_id_of_the_last_message(self) -> None:
        log = await queue_broadcast(self.session, text="hi", audience="users", created_by="owner")
        send = self.bot.send_message

        async def stopped_while_sending(*args, **options):
            await cancel_broadcast(self.session, log.id)
            return await send(*args, **options)

        self.bot.send_message = stopped_while_sending
        await self.run_all(log.id)
        self.assertEqual(len(self.bot.chats), 1)
        self.assertEqual((await self.take_back(log.id)).total, 1)

    async def test_a_chat_that_fails_keeps_its_row_so_the_change_can_be_started_again(self) -> None:
        log = await self.platform_broadcast()
        self.bot.behaviour = {
            1001: forbidden("Forbidden: bot was blocked by the user"),
            1002: TelegramNetworkError(method=MagicMock(), message="timeout"),
        }
        first = await self.take_back(log.id)
        await self.work()
        self.assertEqual((await self.state(first.id))[::2], ("done", 2))
        self.bot.behaviour = {}
        self.assertEqual((await self.take_back(log.id)).total, 2)
        await self.work()
        self.assertEqual(self.bot.chats, {})

    async def test_a_message_the_reader_already_deleted_counts_as_done(self) -> None:
        log = await self.platform_broadcast()
        self.bot.chats.clear()
        change = await self.take_back(log.id)
        await self.work()
        self.assertEqual((await self.state(change.id))[::2], ("done", 0))

    async def test_a_flood_wait_stops_the_batch_and_goes_on_later_from_the_same_chat(self) -> None:
        log = await self.platform_broadcast()
        self.bot.behaviour = {1002: TelegramRetryAfter(method=MagicMock(), message="flood", retry_after=60)}
        change = await self.take_back(log.id)
        await self.work()
        await self.work()
        self.assertEqual(self.bot.calls, [("delete", 1001), ("delete", 1002)])
        self.bot.behaviour = {}
        await self.session.execute(update(BroadcastChange).values(locked_until=None))
        await self.session.commit()
        await self.work()
        self.assertEqual((await self.state(change.id))[0], "done")
        self.assertEqual(self.bot.chats, {})

    async def test_after_48_hours_the_ids_are_forgotten_and_nothing_is_offered(self) -> None:
        log = await self.platform_broadcast()
        await self.session.execute(update(BroadcastMessage).values(sent_at=datetime.now(timezone.utc) - timedelta(hours=49)))
        await self.session.commit()
        self.assertEqual((await changes.change_view(self.session, log)).reachable, 0)
        with self.assertRaisesRegex(ValueError, changes.NOTHING_LEFT):
            await self.take_back(log.id)
        await self.work()
        self.assertEqual((await self.session.scalars(select(BroadcastMessage.user_id))).all(), [])

    async def test_the_history_row_stays_while_its_message_is_being_taken_back(self) -> None:
        log = await self.platform_broadcast()
        await self.take_back(log.id)
        self.assertFalse(await delete_broadcast_log(self.session, log.id))
        self.assertEqual(await clear_broadcast_history(self.session), 0)
        await self.work()
        self.assertTrue(await delete_broadcast_log(self.session, log.id))


class EditTests(ChangeCase):
    async def test_every_reader_gets_the_new_text_with_their_own_name_and_the_buttons_stay(self) -> None:
        buttons = await broadcast_buttons(self.session, [ButtonInput("support", "پشتیبانی")], shop_id=None)
        log = await self.platform_broadcast()
        await self.session.execute(update(BroadcastLog).values(buttons=buttons))
        await self.session.commit()
        await self.edit(log.id, "<b>سلام {user_name}</b>")
        await self.work()
        self.assertTrue(all(text.startswith("<b>سلام ") and "{" not in text for text in self.bot.texts()))
        markups = [chat["markup"] for chat in self.bot.chats.values()]
        self.assertTrue(all(markup.inline_keyboard[0][0].text == "پشتیبانی" for markup in markups))
        await self.session.refresh(log)
        self.assertEqual(log.text, "<b>سلام {user_name}</b>")

    async def test_bad_text_or_no_change_queues_nothing(self) -> None:
        log_id = (await self.platform_broadcast("متن")).id
        for text in ("", "<b>", "x" * 4001, "متن"):
            with self.subTest(text=text[:5]), self.assertRaises(ValueError):
                await self.edit(log_id, text)
            await self.session.rollback()
        self.assertIsNone(await self.session.scalar(select(BroadcastChange)))

    async def test_one_change_at_a_time_and_a_removal_replaces_an_edit(self) -> None:
        log = await self.platform_broadcast()
        edit = await self.edit(log.id, "تازه")
        self.assertEqual((await self.edit(log.id, "تازه")).id, edit.id)
        with self.assertRaisesRegex(ValueError, changes.EDIT_RUNNING):
            await self.edit(log.id, "دیگر")
        await self.take_back(log.id)
        with self.assertRaisesRegex(ValueError, changes.DELETE_RUNNING):
            await self.edit(log.id, "دیگر")
        await self.work()
        self.assertEqual(self.bot.chats, {})
        self.assertNotIn("edit", dict(self.bot.calls))

    async def test_the_caption_of_a_photo_is_edited_within_its_own_limit(self) -> None:
        log = await self.platform_broadcast()
        await self.session.execute(update(BroadcastLog).values(media_kind="photo", media_file_id="f"))
        await self.session.commit()
        with self.assertRaises(ValueError):
            await self.edit(log.id, "x" * 1025)
        captions = []

        async def edit_caption(chat_id, message_id, caption, parse_mode, reply_markup):
            captions.append(caption)

        self.bot.edit_message_caption = edit_caption
        await self.edit(log.id, "زیرنویس")
        await self.work()
        self.assertEqual(set(captions), {"زیرنویس"})


class TenantTests(ChangeCase):
    async def test_no_other_tenant_can_change_a_message(self) -> None:
        platform, shop = await self.platform_broadcast(), await self.shop_broadcast()
        for log_id, tenant in ((shop.id, None), (shop.id, SHOP_B), (platform.id, SHOP_A)):
            with self.subTest(log_id=log_id, tenant=tenant):
                with self.assertRaisesRegex(ValueError, changes.NOT_FOUND):
                    await self.take_back(log_id, tenant)
                with self.assertRaisesRegex(ValueError, changes.NOT_FOUND):
                    await self.edit(log_id, "x", tenant)
        await self.take_back(shop.id, SHOP_A)
        await self.work()
        self.assertEqual(self.bot.texts(), {"hello"})

    async def test_a_shop_without_the_permission_cannot_edit_a_link_in(self) -> None:
        log = await self.shop_broadcast()
        with self.assertRaises(ValueError):
            await self.edit(log.id, '<a href="https://e.example">x</a>', SHOP_A)
        await self.session.rollback()
        await self.session.refresh(log)
        self.assertEqual(log.text, "سلام")

    async def test_a_shop_whose_bot_is_gone_ends_the_change(self) -> None:
        log = await self.shop_broadcast()
        change = await self.take_back(log.id, SHOP_A)
        self.bot = None
        await self.work()
        self.assertEqual((await self.state(change.id))[0], "failed")

    async def test_the_pages_use_the_signed_in_shop_and_say_what_went_wrong(self) -> None:
        log = await self.shop_broadcast()
        tenant = {"shop": SHOP_B}
        app = FastAPI()

        async def db():
            async with self.Session() as session:
                yield session

        register_broadcast_detail_routes(
            app, path="/m", resolve=lambda _staff: BroadcastPage(tenant["shop"], "/m"), guard=lambda: {"username": "s"},
            render=lambda *_args: HTMLResponse("ok"), get_db=db,
        )
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://t") as client:
            for path, data in (("take-back", {}), ("edit", {"text": "نو"})):
                answer = await client.post(f"/m/history/{log.id}/{path}", data=data)
                self.assertIn("err=", answer.headers["location"])
            self.assertIsNone(await self.session.scalar(select(BroadcastChange)))
            tenant["shop"] = SHOP_A
            answer = await client.post(f"/m/history/{log.id}/edit", data={"text": "نو"})
            self.assertIn(f"/m/history/{log.id}?ok=", answer.headers["location"])


class ChangeMigrationTests(unittest.TestCase):
    def test_upgrade_and_downgrade_run_twice_and_keep_the_history(self) -> None:
        spec = importlib.util.spec_from_file_location("changes", ROOT / "alembic/versions/0228_broadcast_changes.py")
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = scoped_sync_engine()
        with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
            conn.execute(sa.text("CREATE TABLE bot_users (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("CREATE TABLE broadcast_logs (id INTEGER PRIMARY KEY)"))
            conn.execute(sa.text("INSERT INTO broadcast_logs VALUES (1)"))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO broadcast_changes (broadcast_id, kind) VALUES (1, 'delete')"))
            migration.upgrade()
            with self.assertRaises(sa.exc.IntegrityError), conn.begin_nested():
                conn.execute(sa.text("INSERT INTO broadcast_changes (broadcast_id, kind) VALUES (1, 'edit')"))
            migration.downgrade()
            migration.downgrade()
            self.assertEqual(conn.scalar(sa.text("SELECT count(*) FROM broadcast_logs")), 1)
            self.assertFalse(sa.inspect(conn).has_table("broadcast_changes"))
        engine.dispose()


if __name__ == "__main__":
    unittest.main()
