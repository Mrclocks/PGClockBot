"""The bots start by themselves once Telegram answers, and nothing sent meanwhile is thrown away."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from aiogram.types import CallbackQuery, Chat, Document, Message, PhotoSize, Update, User

from app.bot.stale_updates import UPDATE_MAX_AGE, StaleUpdateMiddleware
from app.db.models import JobLastRun, ResellerProfile
from app.services import bot_polling, reseller_bots, service_startup
from app.services.job_schedule import CATCH_UP_DELAY, catch_up_times, load_last_runs, recorded
from app.services.reseller_bots import START_CONCURRENCY, ResellerBotManager
from tests.postgres_support import PostgresTestCase, add_shop_users

NOW = datetime.now(timezone.utc)
PERSON = User(id=5, is_bot=False, first_name="A")


async def _until(ready, seconds: float = 2) -> None:
    async with asyncio.timeout(seconds):
        while not ready():  # noqa: ASYNC110 - polls plain test state, nothing sets an event
            await asyncio.sleep(0.005)


def _message(age: timedelta, **fields) -> Message:
    return Message(message_id=1, date=datetime.now(timezone.utc) - age, chat=Chat(id=5, type="private"), from_user=PERSON, **fields)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        settings = SimpleNamespace(webhook_url="", webhook_path="/w", webhook_secret_token="s" * 20, admin_ids=[],
                                   pg_base_url="")
        for item in (
            patch.object(service_startup, "RETRY_FIRST_SEC", 0.01),
            patch.object(service_startup, "get_settings", return_value=settings),
            patch.object(service_startup, "get_pg", return_value=SimpleNamespace(ensure_token=AsyncMock())),
            patch.object(bot_polling, "RETRY_FIRST_SEC", 0.01),
        ):
            item.start()
            self.addCleanup(item.stop)
        self.settings = settings
        self.connected = AsyncMock()
        self.shops = SimpleNamespace(keep_starting=AsyncMock(), stop_all=AsyncMock())

    def bot(self, **methods) -> SimpleNamespace:
        async def idle(**_):
            await asyncio.sleep(3600)

        defaults = {
            "id": 1, "get_me": AsyncMock(return_value=SimpleNamespace(username="b", id=1)),
            "delete_webhook": AsyncMock(), "set_webhook": AsyncMock(), "get_updates": AsyncMock(side_effect=idle),
        }
        return SimpleNamespace(**(defaults | methods))

    async def run_with(self, bot, ready) -> None:
        dispatcher = SimpleNamespace(resolve_used_update_types=lambda: ["message"], feed_update=AsyncMock())
        runtime = service_startup.BotRuntime(bot, dispatcher, self.shops, self.connected)
        runtime.start()
        try:
            await _until(ready)
        finally:
            await runtime.stop()

    async def test_the_bot_and_its_jobs_start_when_telegram_answers_later(self) -> None:
        me = SimpleNamespace(username="b", id=1)
        bot = self.bot(get_me=AsyncMock(side_effect=[ConnectionError("down"), TimeoutError(), me]))
        await self.run_with(bot, lambda: bot.get_updates.await_count)
        self.connected.assert_awaited_once_with(bot)
        self.shops.stop_all.assert_awaited_once()

    async def test_shop_bots_start_even_while_the_main_bot_cannot(self) -> None:
        bot = self.bot(get_me=AsyncMock(side_effect=ConnectionError("down")))
        await self.run_with(bot, lambda: self.shops.keep_starting.await_count)
        self.connected.assert_not_awaited()

    async def test_messages_sent_while_the_service_was_down_are_kept(self) -> None:
        bot = self.bot()
        await self.run_with(bot, lambda: bot.get_updates.await_count)
        self.assertFalse(bot.delete_webhook.await_args.kwargs["drop_pending_updates"])

    async def test_a_refused_webhook_falls_back_to_polling_and_keeps_waiting_messages(self) -> None:
        self.settings.webhook_url = "https://shop.example"
        bot = self.bot(set_webhook=AsyncMock(side_effect=ConnectionError("refused")))
        await self.run_with(bot, lambda: bot.get_updates.await_count)
        self.assertFalse(bot.set_webhook.await_args.kwargs["drop_pending_updates"])

    async def test_polling_goes_on_after_errors_and_moves_past_handled_updates(self) -> None:
        got: list[int] = []

        async def idle(**_):
            await asyncio.sleep(3600)

        answers = iter([ConnectionError("cut"), [SimpleNamespace(update_id=7)]])

        async def updates(**kwargs):
            answer = next(answers, None)
            if answer is None:
                self.assertEqual(kwargs["offset"], 8)
                return await idle()
            if isinstance(answer, Exception):
                raise answer
            return answer

        async def submit(update) -> None:
            got.append(update.update_id)

        bot = self.bot(get_updates=AsyncMock(side_effect=updates),
                       delete_webhook=AsyncMock(side_effect=[ConnectionError("cut"), True]))
        poll = asyncio.create_task(bot_polling.poll_updates(bot, submit, label="t"))
        await _until(lambda: bot.get_updates.await_count == 3)
        poll.cancel()
        self.assertEqual(got, [7])
        self.assertEqual(bot.delete_webhook.await_count, 2, "a webhook that could not be removed is removed later")


class StaleUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def handled(self, **fields) -> bool:
        handler = AsyncMock()
        await StaleUpdateMiddleware()(handler, Update(update_id=1, **fields), {})
        return handler.await_count == 1

    async def test_only_an_old_plain_message_is_left_out(self) -> None:
        old = UPDATE_MAX_AGE + timedelta(minutes=1)
        photo = PhotoSize(file_id="f", file_unique_id="u", width=1, height=1)
        document = Document(file_id="f", file_unique_id="u")
        self.assertFalse(await self.handled(message=_message(old, text="سلام")))
        self.assertTrue(await self.handled(message=_message(UPDATE_MAX_AGE - timedelta(minutes=5), text="سلام")))
        self.assertTrue(await self.handled(message=_message(old, photo=[photo])), "a photo may be a receipt")
        self.assertTrue(await self.handled(message=_message(old, document=document)), "a file may be a receipt")

    async def test_a_tap_under_an_old_message_is_handled(self) -> None:
        tap = CallbackQuery(id="1", from_user=PERSON, chat_instance="c", data="x",
                            message=_message(timedelta(days=30), text="منو"))
        self.assertTrue(await self.handled(callback_query=tap))


class ShopStartTests(PostgresTestCase):
    async def asyncSetUp(self) -> None:
        await super().asyncSetUp()
        await add_shop_users(self.Session, *range(1, 13))
        async with self.Session() as session:
            session.add_all(
                ResellerProfile(id=n, user_id=n, bot_token=f"{n}:t", is_active=n != 12,
                                setup_completed_at=NOW)
                for n in range(1, 13)
            )
            await session.commit()
        for item in (
            patch.object(reseller_bots, "SessionLocal", self.Session),
            patch.object(reseller_bots, "START_RETRY_FIRST_SEC", 0.01),
            patch.object(reseller_bots, "reveal_bot_token", side_effect=lambda token: token),
        ):
            item.start()
            self.addCleanup(item.stop)

    async def test_shops_start_together_up_to_the_cap_and_failed_ones_are_tried_again(self) -> None:
        manager = ResellerBotManager(MagicMock(), scheduler=MagicMock())
        attempts: dict[int, int] = {}
        running = peak = 0

        async def start(profile_id, token, bot_telegram_id=None) -> bool:
            nonlocal running, peak
            attempts[profile_id] = attempts.get(profile_id, 0) + 1
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            if profile_id == 3 and attempts[3] < 3:
                return False
            if profile_id == 4 and attempts[4] < 2:
                raise ConnectionError("Telegram unavailable")
            manager._bots[profile_id] = MagicMock()
            return True

        with patch.object(manager, "start_reseller", start):
            await asyncio.wait_for(manager.keep_starting(), 5)
        self.assertEqual(attempts, {n: {3: 3, 4: 2}.get(n, 1) for n in range(1, 12)})
        self.assertEqual(peak, START_CONCURRENCY)

    async def test_a_shop_switched_off_meanwhile_is_not_tried_again(self) -> None:
        manager = ResellerBotManager(MagicMock(), scheduler=MagicMock())
        tried: list[int] = []

        async def start(profile_id, token, bot_telegram_id=None) -> bool:
            tried.append(profile_id)
            async with self.Session() as session:
                (await session.get(ResellerProfile, profile_id)).is_active = False
                await session.commit()
            return False

        with patch.object(manager, "start_reseller", start):
            await asyncio.wait_for(manager.keep_starting(), 5)
        self.assertEqual(sorted(tried), list(range(1, 12)))


class SlowJobTests(PostgresTestCase):
    def test_an_overdue_job_runs_soon_and_a_recent_one_keeps_its_time(self) -> None:
        day = timedelta(hours=24)
        times = catch_up_times(
            {"late": day, "never": day, "recent": day, "clock_moved": day},
            {"late": NOW - 3 * day, "recent": NOW - timedelta(hours=20), "clock_moved": NOW + 9 * day}, now=NOW,
        )
        self.assertEqual(times["late"], NOW + CATCH_UP_DELAY)
        self.assertGreater(times["never"], times["late"], "overdue jobs do not all start in the same second")
        self.assertEqual(times["recent"], NOW + timedelta(hours=4))
        self.assertEqual(times["clock_moved"], NOW + day)

    async def test_a_finished_run_is_remembered_and_a_failed_store_does_not_fail_the_job(self) -> None:
        job = AsyncMock(return_value="done")
        await recorded("slow", job, self.Session)()
        await recorded("slow", job, self.Session)()
        async with self.Session() as session:
            self.assertEqual(list(await load_last_runs(session)), ["slow"])
            self.assertIsNotNone(await session.get(JobLastRun, "slow"))
        with self.assertLogs("app.services.job_schedule", "WARNING"):
            self.assertEqual(await recorded("slow", job, MagicMock(side_effect=OSError("down")))(), "done")


if __name__ == "__main__":
    unittest.main()
