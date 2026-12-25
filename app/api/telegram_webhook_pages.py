"""The webhook path Telegram posts the platform bot's updates to."""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.types import Update
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from app.services.bot_updates import get_update_scheduler
from app.services.security_policy import WEBHOOK_MAX_BODY_BYTES, content_length_ok

logger = logging.getLogger(__name__)

SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def _digest(value: str) -> bytes:
    # Hashing both sides keeps compare_digest from raising on a length mismatch.
    return hashlib.sha256(value.encode("utf-8")).digest()


def register_telegram_webhook(app: FastAPI, *, path: str, bot: Bot, dp: Dispatcher, secret: str) -> None:
    expected = _digest(secret)

    @app.post(path)
    async def telegram_webhook(request: Request) -> Any:
        header = (request.headers.get(SECRET_HEADER) or "").strip()
        if not header or not secrets.compare_digest(_digest(header), expected):
            logger.warning(
                "Telegram webhook rejected (missing/invalid secret token) — "
                "if behind nginx, enable underscores_in_headers"
            )
            return JSONResponse({"ok": False}, status_code=403)
        if not content_length_ok(request.headers.get("content-length"), WEBHOOK_MAX_BODY_BYTES):
            return JSONResponse({"ok": False}, status_code=413)
        body = await request.body()
        if len(body) > WEBHOOK_MAX_BODY_BYTES:
            return JSONResponse({"ok": False}, status_code=413)
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            return JSONResponse({"ok": False}, status_code=400)
        try:
            update = Update.model_validate(data, context={"bot": bot})
        except ValidationError as exc:
            # The secret says it is from Telegram. Any error answer makes Telegram send it again and
            # hold back the updates behind it, so an unreadable one is accepted and dropped.
            logger.warning("Telegram webhook: dropped an update that could not be read (%d errors)", exc.error_count())
            return {"ok": True}
        # Answer Telegram as soon as the update is queued, not after it is handled: a slow handler
        # would hold Telegram's delivery connection and could make it resend the update. The
        # scheduler keeps one customer's updates in order. An update queued at the moment the
        # process dies is not resent, as with polling, where the offset also moves on fetch.
        await get_update_scheduler().submit(dp, bot, update)
        return {"ok": True}
