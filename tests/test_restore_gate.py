"""While a restore replaces the database, customer traffic and jobs are held, not served half-restored."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.types import Update
from fastapi import FastAPI
from starlette.testclient import TestClient

from app.api.restore_gate_middleware import register_restore_gate
from app.bot.restore_gate import RestoreGateMiddleware
from app.services.job_metrics import tracked_job
from app.services.restore_gate import GATE_MESSAGE, close_gate, open_gate


TELEGRAM_HEADER = "X-Telegram-Bot-Api-Secret-Token"


@pytest.fixture
def closed_gate():
    close_gate()
    yield
    open_gate()


def _app() -> TestClient:
    app = FastAPI()
    register_restore_gate(app)

    @app.get("/miniapp/api/services")
    async def services():
        return {"ok": True}

    @app.get("/backup/status")
    async def status():
        return {"state": "running"}

    @app.post("/telegram/webhook")
    async def webhook():
        return {"ok": True}

    @app.post("/telegram/shop/7")
    async def shop_webhook():
        return {"ok": True}

    @app.post("/pay/callback")
    async def payment_callback():
        return {"ok": True}

    return TestClient(app)


def test_customer_requests_get_503_while_the_gate_is_closed(closed_gate):
    response = _app().get("/miniapp/api/services")
    assert response.status_code == 503
    assert response.json()["error"] == GATE_MESSAGE
    assert response.headers["retry-after"] == "60"


def test_restore_progress_and_telegram_webhooks_stay_open(closed_gate):
    client = _app()
    assert client.get("/backup/status").json() == {"state": "running"}
    for path in ("/telegram/webhook", "/telegram/shop/7"):
        delivered = client.post(path, headers={TELEGRAM_HEADER: "x"})
        assert delivered.json() == {"ok": True}


def test_the_telegram_header_opens_no_other_path(closed_gate):
    client = _app()
    assert client.get("/miniapp/api/services", headers={TELEGRAM_HEADER: "x"}).status_code == 503
    assert client.post("/pay/callback", headers={TELEGRAM_HEADER: "x"}).status_code == 503


def test_a_webhook_path_without_the_telegram_header_is_held(closed_gate):
    assert _app().post("/telegram/webhook").status_code == 503


def test_requests_are_served_normally_when_the_gate_is_open():
    assert _app().get("/miniapp/api/services").json() == {"ok": True}


def test_scheduled_jobs_skip_their_run_while_the_gate_is_closed(closed_gate):
    ran = []

    async def job() -> str:
        ran.append(1)
        return "done"

    assert asyncio.run(tracked_job("t", job)()) is None
    assert ran == []
    open_gate()
    assert asyncio.run(tracked_job("t", job)()) == "done"


def test_bot_updates_get_a_notice_and_reach_no_handler(closed_gate):
    message = SimpleNamespace(answer=AsyncMock())
    update = Update.model_construct(update_id=1, message=message, callback_query=None)
    handler = AsyncMock()

    asyncio.run(RestoreGateMiddleware()(handler, update, {}))

    handler.assert_not_awaited()
    message.answer.assert_awaited_once_with(GATE_MESSAGE)


def test_button_presses_get_the_notice_as_an_alert(closed_gate):
    callback = SimpleNamespace(answer=AsyncMock())
    update = Update.model_construct(update_id=1, message=None, callback_query=callback)
    handler = AsyncMock()

    asyncio.run(RestoreGateMiddleware()(handler, update, {}))

    handler.assert_not_awaited()
    callback.answer.assert_awaited_once_with(GATE_MESSAGE, show_alert=True)


def test_bot_updates_reach_handlers_when_the_gate_is_open():
    update = Update.model_construct(update_id=1, message=None, callback_query=None)
    handler = AsyncMock(return_value="handled")
    assert asyncio.run(RestoreGateMiddleware()(handler, update, {})) == "handled"

