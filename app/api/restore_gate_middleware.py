"""Answer web requests with 503 while a backup restore holds customer traffic.

The restore's own progress endpoint, health probes and static files stay open so the admin's page
can follow the restore and the restart. Telegram webhook deliveries pass through: the bot's gate
middleware answers them, so the customer sees a notice instead of a silent retry.
"""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from app.services.restore_gate import GATE_MESSAGE, gate_closed, path_open_during_restore

RETRY_AFTER_SEC = "60"
TELEGRAM_SECRET_HEADER = "x-telegram-bot-api-secret-token"


def _wants_json(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    return "application/json" in accept or request.url.path.startswith(("/api/", "/miniapp/api"))


def register_restore_gate(app: FastAPI) -> None:
    @app.middleware("http")
    async def restore_gate(request: Request, call_next) -> Response:
        path = request.url.path
        if not gate_closed() or path_open_during_restore(path) or TELEGRAM_SECRET_HEADER in request.headers:
            return await call_next(request)
        headers = {"Retry-After": RETRY_AFTER_SEC, "Cache-Control": "no-store"}
        if _wants_json(request):
            return JSONResponse({"ok": False, "error": GATE_MESSAGE}, status_code=503, headers=headers)
        return PlainTextResponse(GATE_MESSAGE, status_code=503, headers=headers)
