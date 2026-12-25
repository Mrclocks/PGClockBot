"""The platform bot's webhook accepts only Telegram's secret header and queues valid updates."""

from __future__ import annotations

import logging
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.main as app_main
from app.api.telegram_webhook_pages import SECRET_HEADER, register_telegram_webhook
from app.services.security_policy import WEBHOOK_MAX_BODY_BYTES

SECRET = "webhook-secret-123"
PATH = "/tg/hook"


class TelegramWebhookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scheduler = MagicMock(submit=AsyncMock())
        patcher = patch("app.api.telegram_webhook_pages.get_update_scheduler", return_value=self.scheduler)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.bot, self.dp = MagicMock(), MagicMock()
        api = FastAPI()
        register_telegram_webhook(api, path=PATH, bot=self.bot, dp=self.dp, secret=SECRET)
        self.client = TestClient(api)

    def post(self, body: bytes = b'{"update_id": 7}', **headers: str):
        return self.client.post(PATH, content=body, headers=headers)

    def test_a_missing_or_wrong_secret_is_refused(self) -> None:
        for headers in ({}, {SECRET_HEADER: "wrong"}, {SECRET_HEADER: SECRET + "x"}, {SECRET_HEADER: " "}):
            with self.subTest(headers=headers):
                self.assertEqual(self.post(**headers).status_code, 403)
        self.scheduler.submit.assert_not_awaited()

    def test_the_right_secret_queues_the_update(self) -> None:
        response = self.post(**{SECRET_HEADER: SECRET})
        self.assertEqual((response.status_code, response.json()), (200, {"ok": True}))
        dp, bot, update = self.scheduler.submit.await_args.args
        self.assertEqual((dp, bot, update.update_id), (self.dp, self.bot, 7))

    def test_a_body_that_is_not_json_or_too_large_is_refused(self) -> None:
        self.assertEqual(self.post(b"not json", **{SECRET_HEADER: SECRET}).status_code, 400)
        self.assertEqual(self.post(b"x" * (WEBHOOK_MAX_BODY_BYTES + 1), **{SECRET_HEADER: SECRET}).status_code, 413)
        self.scheduler.submit.assert_not_awaited()

    def test_an_update_that_cannot_be_read_is_accepted_and_dropped(self) -> None:
        for body in (b'{"update_id": "hostile-text"}', b"[]", b"null"):
            with self.subTest(body=body), self.assertLogs("app.api.telegram_webhook_pages", logging.WARNING) as logs:
                self.assertEqual(self.post(body, **{SECRET_HEADER: SECRET}).status_code, 200)
            self.assertNotIn("hostile-text", "".join(logs.output))
        self.scheduler.submit.assert_not_awaited()

    def test_a_large_body_sent_without_a_length_is_refused(self) -> None:
        chunks = iter([b"x" * WEBHOOK_MAX_BODY_BYTES, b"x"])
        response = self.client.post(PATH, content=chunks, headers={SECRET_HEADER: SECRET})
        self.assertEqual(response.status_code, 413)
        self.scheduler.submit.assert_not_awaited()

    def test_an_empty_secret_never_matches_a_missing_header(self) -> None:
        api = FastAPI()
        register_telegram_webhook(api, path=PATH, bot=self.bot, dp=self.dp, secret="")
        self.assertEqual(TestClient(api).post(PATH, content=b'{"update_id": 7}').status_code, 403)
        self.scheduler.submit.assert_not_awaited()


class KeepAliveTests(unittest.TestCase):
    def test_an_idle_connection_outlives_the_pause_between_two_taps_and_a_proxys_own_limit(self) -> None:
        api = FastAPI()
        with patch.object(app_main.uvicorn, "run") as run:
            app_main.serve_panel(api, {"ssl_certfile": "cert.pem"})
        self.assertIs(run.call_args.args[0], api)
        options = run.call_args.kwargs
        self.assertGreater(options["timeout_keep_alive"], 60)
        self.assertEqual(options["ssl_certfile"], "cert.pem")


class PanelEntryLogTests(unittest.TestCase):
    GATE_URL = "http://panel.test:8080/?setup_gate=one-time-token-abc"

    def announce(self, *, setup_complete: bool, creds: dict) -> str:
        with (
            patch.object(app_main, "is_setup_complete", return_value=setup_complete),
            patch.object(app_main, "persist_setup_entry_url", return_value=self.GATE_URL),
            self.assertLogs(app_main.logger, level=logging.INFO) as logs,
        ):
            app_main.announce_panel_entry(creds, "http://panel.test:8080/")
        return "\n".join(logs.output)

    def test_first_run_points_to_the_hint_file_and_never_logs_the_gate_token(self) -> None:
        output = self.announce(setup_complete=False, creds={})
        self.assertNotIn("one-time-token-abc", output)
        self.assertIn(str(app_main.SETUP_ENTRY_FILE), output)

    def test_a_finished_setup_logs_the_panel_address(self) -> None:
        output = self.announce(setup_complete=True, creds={"username": "owner", "password": "hash"})
        self.assertIn("Web panel ready", output)
        self.assertNotIn("one-time-token-abc", output)


class LibraryLogLevelTests(unittest.TestCase):
    def test_http_client_request_lines_with_the_bot_token_are_not_logged(self) -> None:
        # httpx logs each request URL at INFO, and Telegram URLs carry the bot token.
        for name in ("httpx", "httpcore"):
            with self.subTest(logger=name):
                self.assertGreaterEqual(logging.getLogger(name).level, logging.WARNING)
