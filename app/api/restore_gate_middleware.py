"""Answer web requests with 503 while a backup restore holds customer traffic.

The restore's own progress endpoint, health probes and static files stay open so the admin's page
can follow the restore and the restart. Telegram webhook deliveries pass through: the bot's gate
middleware answers them, so the customer sees a notice instead of a silent retry. Only a POST to one
of the webhook paths counts as a delivery; the secret-token header alone opens no other path, and
the webhook handler itself still checks the token.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from app.config import get_settings
from app.services.restore_gate import GATE_MESSAGE, gate_closed, path_open_during_restore
from app.services.setup_wizard import telegram_webhook_endpoint
from app.services.shop_bot_webhook import SHOP_WEBHOOK_PREFIX

RETRY_AFTER_SEC = "60"
TELEGRAM_SECRET_HEADER = "x-telegram-bot-api-secret-token"


def _wants_json(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    return "application/json" in accept or request.url.path.startswith(("/api/", "/miniapp/api"))


def _is_telegram_delivery(request: Request) -> bool:
    if request.method != "POST" or TELEGRAM_SECRET_HEADER not in request.headers:
        return False
    path = request.url.path
    if path.startswith(SHOP_WEBHOOK_PREFIX + "/"):
        return True
    settings = get_settings()
    _base, webhook_path, _full = telegram_webhook_endpoint(settings.webhook_url, settings.webhook_path)
    return path == webhook_path


def register_restore_gate(app: FastAPI) -> None:
    @app.middleware("http")
    async def restore_gate(request: Request, call_next) -> Response:
        path = request.url.path
        if not gate_closed() or path_open_during_restore(path) or _is_telegram_delivery(request):
            return await call_next(request)
        headers = {"Retry-After": RETRY_AFTER_SEC, "Cache-Control": "no-store"}
        if _wants_json(request):
            return JSONResponse({"ok": False, "error": GATE_MESSAGE}, status_code=503, headers=headers)
        return PlainTextResponse(GATE_MESSAGE, status_code=503, headers=headers)
