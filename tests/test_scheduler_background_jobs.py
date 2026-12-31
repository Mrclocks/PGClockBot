"""Operational jobs must run before Telegram notification jobs are attached."""

from __future__ import annotations

import asyncio
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI

from app.jobs import scheduler as jobs


OPERATIONS = {
    "billing_tick",
    # Tells usage representatives when their price changed; opens its own bots.
    "payg_rate_notices",
    # Closes last month's credit statements and applies the overdue ladder; needs no running bot.
    "credit_cycle",
    # Credits cashback whose hold has passed; needs no running bot.
    "cashback_mature",
    # Credits referral rewards whose wait has passed; needs no running bot.
    "referral_reward_mature",
    # Makes gifts usable after their hold and closes expired ones; needs no running bot.
    "reward_grants",
    # Issues win-back coupons and opens each shop's bot for the notices itself; needs no running bot.
    "coupon_win_back",
    "pg_admin_subscription",
    # Deletes the order and payment rows each shop chose for automatic deletion; needs no running bot.
    "order_purge",
    # Cancels unpaid orders past the expiry a shop switched on (off by default); needs no running bot.
    "pending_order_expiry",
    # Queues one reminder for purchases left unpaid (off by default); needs no running bot.
    "unpaid_order_reminder",
    "scheduled_backup",
    "connection_status",
    # Cheap authenticated probe that heals/rebuilds the PasarGuard link; needs no bot.
    "pg_link_watchdog",
    # Reads the node list and messages the owners through its own bot instance.
    "pg_node_alerts",
    "bbc_settlement_poll",
    # Re-reads open CardPay payments and finishes crashed settles; needs no running bot.
    "cardpay_settlement_poll",
    "psp_settlement_poll",
    # Retries paid orders the panel did not apply; needs no running bot.
    "paid_order_recovery",
    "volume_external_sync",
    "chat_message_purge",
    # Deletes subscription rows of panel admins the panel confirms are gone; needs no running bot.
    "admin_subscription_cleanup",
    # Turns held customers and shops off on the panel, and back on at release; needs no running bot.
    "account_holds",
    "representative_families", "representative_roles",
    # Turns single held services off on the panel, and back on at release; needs no running bot.
    "service_holds",
    # Queues the warnings before an expired service is deleted; needs no running bot.
    "service_cleanup",
    # Puts timed quick switches back when their time comes; needs no running bot.
    "switch_reverts",
    # Renews the panel certificate before it expires; needs no running bot.
    "ssl_renewal",
    # Approves card receipts nobody reviewed in time; opens the bot it needs only when a receipt is due.
    "scheduled_receipt_approval",
    # Reads each converting shop's API rate into memory; needs no running bot.
    "crypto_rate_refresh",
    # Copies each bot's Telegram profile photo for its Mini App logo; needs no running bot.
    "bot_profile_photo",
    # Removes cached customer profile photos for the user card; needs no running bot.
    "user_photo_prune",
    # Resumes frozen services at their deadline; queues the notice, so it needs no running bot.
    "service_freezes",
    # Watches on-hold services for their first connection; queues the notice, so it needs no running bot.
    "first_connect",
    # Finishes rewards and reversals that failed right after their sale; needs no running bot.
    "reward_followups",
    # Retries the subscription link rotation of transferred services; needs no running bot.
    "service_transfers",
    # Reads the panel for customer link changes whose answer was lost; needs no running bot.
    "service_link_resets",
    # Gives moved representatives their panel users; needs no running bot.
    "shop_connect", "shop_handover",
    # Compares the bot with the panel after a restore; the bots only answer with a notice until then.
    "restore_review",
    # Gives a representative its account back when its removal was cut off; needs no running bot.
    "shop_closing",
    # Caches each service's connection and usage for audience segments; needs no running bot.
    "service_activity",
    # Remembers the names of the panel's groups and templates; needs no running bot.
    "panel_link_names",
    # Forgets conversation steps nobody continued; needs no running bot.
    "bot_state_purge",
    # Moves an open bulk change of panel users forward, a few steps per run; needs no running bot.
    "pg_bulk_changes",
}
NOTIFICATIONS = {"service_automation", "service_reservations", "expiry", "admin_daily_report", "targeted_campaigns", "broadcast", "channel_posts", "first_use_nudge", "cancellation_notifications", "panel_alert_notifications", "customer_notices", "webhook_watch", "start_watch", "ticket_reminders", "ticket_auto_close", "outage_alerts", "stale_receipts", "verifier_handoff"}


class BackgroundSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.scheduler = AsyncIOScheduler(event_loop=asyncio.get_running_loop())
        self.patch = patch.object(jobs, "scheduler", self.scheduler)
        self.patch.start()

    async def asyncTearDown(self):
        jobs.stop_scheduler()
        await asyncio.sleep(0)
        self.patch.stop()

    async def test_operational_jobs_start_without_a_bot(self):
        jobs.start_background_scheduler()
        self.assertTrue(self.scheduler.running)
        self.assertEqual({job.id for job in self.scheduler.get_jobs()}, OPERATIONS)
        self.assertTrue(all(not job.args for job in self.scheduler.get_jobs()))

    async def test_repeated_start_preserves_schedules_and_does_not_duplicate_jobs(self):
        jobs.start_background_scheduler()
        next_runs = {job.id: job.next_run_time for job in self.scheduler.get_jobs()}
        jobs.start_background_scheduler()
        self.assertEqual(
            {job.id: job.next_run_time for job in self.scheduler.get_jobs()}, next_runs
        )

    async def test_bot_connection_attaches_notifications_to_running_operations(self):
        jobs.start_background_scheduler()
        next_runs = {job.id: job.next_run_time for job in self.scheduler.get_jobs()}
        bot = object()
        jobs.start_scheduler(bot)
        self.assertEqual(
            {job.id for job in self.scheduler.get_jobs()}, OPERATIONS | NOTIFICATIONS
        )
        for job_id, next_run in next_runs.items():
            self.assertEqual(self.scheduler.get_job(job_id).next_run_time, next_run)
        for job_id in NOTIFICATIONS:
            self.assertEqual(self.scheduler.get_job(job_id).args, (bot,))

    async def test_repeated_bot_registration_updates_recipient_without_duplicates(self):
        jobs.start_scheduler(object())
        bot = object()
        jobs.start_scheduler(bot)
        self.assertEqual(len(self.scheduler.get_jobs()), len(OPERATIONS | NOTIFICATIONS))
        for job_id in NOTIFICATIONS:
            self.assertEqual(self.scheduler.get_job(job_id).args, (bot,))

    async def test_cancellation_notices_run_every_ten_seconds_without_overlapping_batches(self) -> None:
        jobs.start_scheduler(object())
        job = self.scheduler.get_job("cancellation_notifications")
        self.assertEqual(job.trigger.interval.total_seconds(), 10)
        self.assertEqual(job.max_instances, 1)
        self.assertTrue(job.coalesce)

    async def test_connection_monitor_runs_each_minute_without_overlapping_batches(self) -> None:
        jobs.start_background_scheduler()
        job = self.scheduler.get_job("connection_status")
        self.assertEqual(job.trigger.interval.total_seconds(), 60)
        self.assertEqual(job.max_instances, 1)
        self.assertTrue(job.coalesce)
        self.assertFalse(job.args)

    async def _check_application_startup(self, *, token):
        from app import main
        from app.config import Settings

        settings = Settings.model_construct(bot_token=token, webhook_url="")
        bot = SimpleNamespace(
            get_me=AsyncMock(side_effect=ConnectionError("Telegram unavailable")),
            session=SimpleNamespace(close=AsyncMock()),
        )
        pg = SimpleNamespace(close=AsyncMock())
        app = None
        dispatcher = SimpleNamespace(storage=SimpleNamespace(close=AsyncMock()))
        shops = SimpleNamespace(keep_starting=AsyncMock(), stop_all=AsyncMock())

        def create_app(*, lifespan):
            nonlocal app
            app = FastAPI(lifespan=lifespan)
            return app

        patches = (
            patch.object(main, "get_settings", return_value=settings),
            patch.object(main, "create_bot", return_value=bot),
            patch.object(main, "create_dispatcher", return_value=dispatcher),
            patch.object(main, "init_reseller_bot_manager", return_value=shops),
            patch.object(main, "run_catch_up", AsyncMock()),
            patch("app.services.service_startup.get_pg", return_value=SimpleNamespace(ensure_token=AsyncMock())),
            patch.object(main, "create_api_app", side_effect=create_app),
            patch.object(main.uvicorn, "run"),
            patch.object(main, "init_db", AsyncMock()),
            patch.object(main, "seed_demo_plan", AsyncMock()),
            patch.object(main, "get_pg", return_value=pg),
            patch.object(main, "load_web_admin", return_value={"password": "test"}),
            patch("app.services.setup_wizard.ensure_web_secret"),
            patch("app.services.setup_wizard.is_setup_complete", return_value=True),
            patch("app.services.setup_wizard.default_http_panel_url", return_value="http://127.0.0.1:9000"),
            patch("app.services.web_auth.repair_web_admin_from_env", return_value={"password": "test"}),
            patch("app.services.service_control.ensure_restart_helper", return_value=(False, "test")),
            patch("app.services.ssl_certs.uvicorn_ssl_kwargs", return_value={}),
        )
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            main.main()
            self.assertIsNotNone(app)
            async with app.router.lifespan_context(app):
                await asyncio.sleep(0.05)  # Telegram is contacted after the panel is open
                self.assertTrue(self.scheduler.running)
                self.assertEqual(
                    {job.id for job in self.scheduler.get_jobs()}, OPERATIONS
                )
            await asyncio.sleep(0)
            self.assertFalse(self.scheduler.running)
            pg.close.assert_awaited_once()
            if token:
                bot.get_me.assert_awaited_once()
                bot.session.close.assert_awaited_once()
                dispatcher.storage.close.assert_awaited_once()
                shops.stop_all.assert_awaited_once()
            else:
                bot.get_me.assert_not_awaited()

    async def test_application_keeps_maintenance_running_when_telegram_is_unavailable(self):
        await self._check_application_startup(token="configured-token")

    async def test_panel_only_application_starts_maintenance_without_a_bot_token(self):
        await self._check_application_startup(token="")
