"""Variza's per-shop webhook address: read a bounded body, hand it to the service, deliver."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from fastapi import Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import SettlementStatus
from app.services.payment_settlement import deliver_psp_once
from app.services.variza_webhook import MAX_BODY_BYTES, WebhookOutcome, handle_webhook, valid_token

logger = logging.getLogger(__name__)


async def _bounded_body(request: Request) -> bytes | None:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            return None
        body.extend(chunk)
    return bytes(body)


def register_variza_webhook(app: Any, get_db: Callable[..., Any]) -> None:
    @app.post("/payments/settlement/variza/{tenant_key}/webhook/{token}")
    async def variza_webhook(
        tenant_key: int, token: str, request: Request, session: AsyncSession = Depends(get_db)
    ) -> JSONResponse:
        if not valid_token(tenant_key, token):
            return JSONResponse({"received": False}, status_code=404)
        body = await _bounded_body(request)
        if body is None:
            return JSONResponse({"received": False}, status_code=413)
        signature = request.headers.get("x-webhook-signature") or ""
        try:
            result = await handle_webhook(session, tenant_key=tenant_key, body=body, signature=signature)
        except ValueError:
            logger.info("Variza webhook could not settle tenant=%s", tenant_key, exc_info=True)
            return JSONResponse({"received": False}, status_code=400)
        settlement = result.settlement
        if result.outcome is WebhookOutcome.HANDLED and settlement and settlement.status == SettlementStatus.SETTLED.value:
            settlement_id = int(settlement.id)
            try:
                await deliver_psp_once(session, settlement)
            except Exception:
                # Delivery has its own retry; Variza must still get its 200 or it re-sends.
                logger.exception("Variza webhook delivery failed settlement=%s", settlement_id)
        received = result.outcome in {WebhookOutcome.HANDLED, WebhookOutcome.IGNORED}
        return JSONResponse({"received": received}, status_code=result.outcome.value)
