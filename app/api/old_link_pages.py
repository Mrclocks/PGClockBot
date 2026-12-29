"""``GET /sub/<id>`` of the bot this install was moved from: sends the customer's app to the link of today."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.login_guard import client_ip
from app.services.old_service_links import MissLimiter, old_link_target

_NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_misses = MissLimiter()


class _HideOldIds(logging.Filter):
    """The id in an old link opens a customer's service, so the request log does not keep it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5 and "/sub/" in str(record.args[2]):
            client, method, path, *rest = record.args
            record.args = (client, method, f"{str(path).split('/sub/')[0]}/sub/***", *rest)
        return True


_hide_old_ids = _HideOldIds()


def register_old_link_routes(app: FastAPI, *, get_db: Callable[..., Any]) -> None:
    logging.getLogger("uvicorn.access").addFilter(_hide_old_ids)

    # The old bot could live in a folder of its domain, and its links carry that folder.
    @app.get("/{folder:path}/sub/{token}", include_in_schema=False)
    @app.get("/sub/{token}", include_in_schema=False)
    async def old_link(request: Request, token: str, session: AsyncSession = Depends(get_db)) -> Response:
        visitor = client_ip(request)
        if _misses.is_blocked(visitor):
            return PlainTextResponse("Too many requests", status_code=429, headers=_NO_STORE)
        target = await old_link_target(session, token)
        if target is None:
            _misses.miss(visitor)
            return PlainTextResponse("Not found", status_code=404, headers=_NO_STORE)
        # Not permanent: an app that remembered the target would miss a later change of the link.
        return RedirectResponse(target, status_code=302, headers=_NO_STORE)
