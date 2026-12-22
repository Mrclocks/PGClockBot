"""The nightly backup runs off the event loop, once a day, and tells admins about problems."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("WEB_SECRET", "x" * 48)

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.db import Base
from app.services import backup as backup_mod
from app.services import backup_schedule as schedule
from app.services import backup_telegram as tg
from app.services.backup_settings import PASSPHRASE_KEY, normalize_backup_setting
from app.services.users import get_setting, set_setting
from tests.postgres_support import scoped_async_engine

AT_THREE = datetime(2026, 11, 2, 3, 5, tzinfo=timezone.utc)


class _Case(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.engine = scoped_async_engine()
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.Session = async_sessionmaker(self.engine, expire_on_commit=False)
        self.archive = Path(self._tmp.name) / "pgclock-backup-x.zip"
        self.archive.write_bytes(b"zip")
        self.bot = MagicMock()
        self.bot.send_document = AsyncMock()
        self.bot.send_message = AsyncMock()
        self.bot.session.close = AsyncMock()
        self.build_threads: list[int] = []
        self.build_kwargs: list[dict] = []
        self.verified = True
        for patcher in (
            patch.object(tg, "_open_bot", return_value=self.bot),
            patch.object(backup_mod, "BACKUP_DIR", Path(self._tmp.name)),
            patch.object(tg, "get_settings", return_value=SimpleNamespace(bot_token="999:PANEL", admin_ids=[11])),
            patch.object(schedule, "create_backup", side_effect=self._build),
            patch.object(schedule, "validate_backup_archive", side_effect=lambda path: (self.verified, "bad", {})),
            patch.object(schedule, "prune_to_configured_retention", AsyncMock(return_value=0)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self._tmp.cleanup()

    def _build(self, **kwargs) -> dict:
        self.build_threads.append(threading.get_ident())
        self.build_kwargs.append(kwargs)
        return {"path": str(self.archive), "id": "x", "include_env": bool(kwargs.get("include_env"))}

    async def run_at(self, moment: datetime) -> str:
        async with self.Session() as session:
            return await schedule.run_nightly_backup(session, moment)

    async def setting(self, key: str) -> str:
        async with self.Session() as session:
            return await get_setting(session, key, "")

    async def enable_delivery(self) -> None:
        async with self.Session() as session:
            await set_setting(session, "backup_telegram_enabled", "1")
            await set_setting(session, PASSPHRASE_KEY, normalize_backup_setting(PASSPHRASE_KEY, "a long passphrase"))
            await session.commit()


class NightlyBackupTests(_Case):
    async def test_backup_is_built_off_the_event_loop(self) -> None:
        self.assertEqual(await self.run_at(AT_THREE), "ok")
        self.assertEqual(len(self.build_threads), 1)
        self.assertNotEqual(self.build_threads[0], threading.get_ident())
        self.assertEqual(await self.setting(schedule.LAST_OK_KEY), AT_THREE.isoformat())
        self.assertEqual(await self.setting(schedule.VERIFY_KEY), "1")

    async def test_other_hours_do_nothing(self) -> None:
        self.assertEqual(await self.run_at(AT_THREE.replace(hour=4)), "skipped")
        self.assertEqual(self.build_threads, [])

    async def test_a_failed_backup_is_tried_again_an_hour_later_and_reported_once(self) -> None:
        with patch.object(schedule, "create_backup", side_effect=OSError("disk full")):
            self.assertEqual(await self.run_at(AT_THREE), "failed")
            self.assertEqual(await self.run_at(AT_THREE.replace(minute=35)), "skipped")
            self.assertEqual(await self.run_at(AT_THREE + timedelta(hours=1)), "failed")
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(await self.run_at(AT_THREE + timedelta(hours=2)), "ok")
        self.assertEqual(await self.run_at(AT_THREE + timedelta(hours=3)), "skipped")

    async def test_retries_go_on_after_midnight_until_one_works(self) -> None:
        async with self.Session() as session:
            await set_setting(session, schedule.HOUR_KEY, "23")
            await session.commit()
        late = AT_THREE.replace(hour=23)
        with patch.object(schedule, "create_backup", side_effect=OSError("disk full")):
            self.assertEqual(await self.run_at(late), "failed")
        self.assertEqual(await self.run_at(late + timedelta(hours=2)), "ok")

    async def test_a_night_missed_while_the_server_was_off_is_caught_up(self) -> None:
        self.assertEqual(await self.run_at(AT_THREE), "ok")
        self.assertEqual(await self.run_at(AT_THREE + timedelta(days=1, hours=9)), "ok")

    async def test_the_failure_of_the_next_night_is_reported_again(self) -> None:
        with patch.object(schedule, "create_backup", side_effect=OSError("disk full")):
            await self.run_at(AT_THREE)
            await self.run_at(AT_THREE + timedelta(days=1))
        self.assertEqual(self.bot.send_message.await_count, 2)

    async def test_failed_backup_is_reported_and_not_marked_ok(self) -> None:
        with patch.object(schedule, "create_backup", side_effect=OSError("/srv/data: disk full")):
            self.assertEqual(await self.run_at(AT_THREE), "failed")
        self.assertEqual(await self.setting(schedule.LAST_OK_KEY), "")
        chat_id, text = self.bot.send_message.await_args.args
        self.assertEqual(chat_id, 11)
        self.assertEqual(text, schedule.FAILED_MESSAGE)
        self.assertNotIn("/srv", text)

    async def test_backup_that_fails_its_check_is_reported_and_not_sent(self) -> None:
        await self.enable_delivery()
        self.verified = False
        self.assertEqual(await self.run_at(AT_THREE), "unverified")
        self.assertEqual(await self.setting(schedule.LAST_OK_KEY), "")
        self.assertEqual(await self.setting(schedule.VERIFY_KEY), "0")
        self.assertEqual(self.bot.send_message.await_args.args[1], schedule.UNVERIFIED_MESSAGE)
        self.bot.send_document.assert_not_awaited()

    async def test_scheduled_backup_with_env_is_sent_only_after_the_risk_is_acknowledged(self) -> None:
        await self.enable_delivery()
        async with self.Session() as session:
            await set_setting(session, schedule.INCLUDE_ENV_KEY, "1")
            await session.commit()
        self.assertEqual(await self.run_at(AT_THREE), "ok")
        self.assertTrue(self.build_kwargs[0]["include_env"])
        self.bot.send_document.assert_not_awaited()

        async with self.Session() as session:
            await set_setting(session, tg.ALLOW_ENV_KEY, "1")
            await set_setting(session, schedule.LAST_ATTEMPT_KEY, "")
            await set_setting(session, schedule.LAST_OK_KEY, "")
            await session.commit()
        self.assertEqual(await self.run_at(AT_THREE), "ok")
        self.bot.send_document.assert_awaited_once()
        self.assertIn(".env", self.bot.send_document.await_args.kwargs["caption"])

    async def test_disabled_schedule_does_nothing(self) -> None:
        async with self.Session() as session:
            await set_setting(session, schedule.ENABLED_KEY, "0")
            await session.commit()
        self.assertEqual(await self.run_at(AT_THREE), "skipped")
        self.assertEqual(self.build_threads, [])


class DeliveryNoticeTests(_Case):
    async def test_too_large_backup_is_announced_instead_of_silently_skipped(self) -> None:
        await self.enable_delivery()
        async with self.Session() as session:
            with patch.object(tg, "MAX_UPLOAD_BYTES", 1):
                status = await tg.send_backup(session, self.archive, include_env=False, caption="c")
        self.assertEqual(status, "skipped")
        self.bot.send_document.assert_not_awaited()
        text = self.bot.send_message.await_args.args[1]
        self.assertIn("وب‌پنل", text)
        self.assertIn("50", text.replace("۵۰", "50"))

    async def test_problem_notice_reaches_admins_with_delivery_off(self) -> None:
        async with self.Session() as session:
            delivered = await tg.notify_backup_problem(session, "x")
        self.assertEqual(delivered, 1)
        markup = self.bot.send_message.await_args.kwargs["reply_markup"]
        self.assertEqual([b.callback_data for row in markup.inline_keyboard for b in row], ["nto:nv:adm:backup"])

    async def test_problem_notice_to_a_separate_backup_bot_has_no_panel_button(self) -> None:
        destination = tg.Destination("token", [5], custom=True)
        with patch.object(tg, "resolve_destination", AsyncMock(return_value=destination)):
            async with self.Session() as session:
                await tg.notify_backup_problem(session, "x")
        self.assertIsNone(self.bot.send_message.await_args.kwargs["reply_markup"])


class BotUploadLimitTests(unittest.IsolatedAsyncioTestCase):
    async def test_upload_over_the_bot_limit_points_to_the_web_panel(self) -> None:
        from app.bot.handlers import admin_backup

        handler = admin_backup.backup_upload_file
        message = MagicMock()
        message.answer = AsyncMock()
        message.document = SimpleNamespace(file_name="b.zip", file_size=admin_backup.BOT_DOWNLOAD_LIMIT_BYTES + 1)
        with patch("app.bot.auth.require_bot_owner", new=AsyncMock(return_value=True)), patch.object(
            admin_backup, "_is_admin", return_value=True
        ), patch.object(admin_backup, "saved_passphrase", new=AsyncMock(return_value="")), patch.object(admin_backup, "_download_upload_bytes", new=AsyncMock()) as download:
            await handler(message, db_user=SimpleNamespace(id=1), state=AsyncMock(), session=AsyncMock())
        download.assert_not_awaited()
        self.assertIn("وب‌پنل", message.answer.await_args.args[0])

    async def test_a_refused_upload_reason_is_escaped_for_telegram_html(self) -> None:
        from app.bot.handlers import admin_backup

        message = MagicMock()
        message.answer = AsyncMock()
        message.document = SimpleNamespace(file_name="b.zip", file_size=1000)
        refused = {"ok": False, "error": "فایل اعلام‌شده در بکاپ نیست: data/<b>x</b>"}
        with patch("app.bot.auth.require_bot_owner", new=AsyncMock(return_value=True)), patch.object(
            admin_backup, "_is_admin", return_value=True
        ), patch.object(admin_backup, "saved_passphrase", new=AsyncMock(return_value="")), patch.object(admin_backup, "_download_upload_bytes", new=AsyncMock(return_value=b"z")), patch.object(
            admin_backup, "save_uploaded_backup", return_value=refused
        ):
            await admin_backup.backup_upload_file(message, db_user=SimpleNamespace(id=1), state=AsyncMock(), session=AsyncMock())
        text = message.answer.await_args.args[0]
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", text)
        self.assertNotIn("<b>", text)


if __name__ == "__main__":
    unittest.main()
