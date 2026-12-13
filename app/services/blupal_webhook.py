"""An unsigned BluPal notification can only bring forward an existing scheduled inquiry."""

from __future__ import annotations

import hmac
import json
import logging
from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.services.public_https import https_public_base
from app.services.security_policy import is_placeholder_secret
from app.db.models import PaymentSettlement, SettlementStatus
from app.services.payment_providers.blupal import invoice_ref
from app.services.payment_settlement import CHANNEL_PSP, PSP_POLL_WINDOW

logger = logging.getLogger(__name__)


def _token(tenant_key: int) -> str:
    secret = get_settings().web_secret.strip()
    if not secret or is_placeholder_secret(secret):
        return ""
    payload = f"blupal-webhook-v1:{tenant_key}".encode()
    return hmac.digest(secret.encode(), payload, "sha256").hex()


def webhook_url(tenant_key: int) -> str:
    base = https_public_base()
    token = _token(tenant_key)
    if not base or not token:
        return ""
    return f"{base}/payments/settlement/blupal/{tenant_key}/webhook/{token}"


def valid_token(tenant_key: int, token: str) -> bool:
    if not 0 <= tenant_key < 2**31 or not token.isascii() or len(token) != 64:
        return False
    return hmac.compare_digest(_token(tenant_key), token)


def _event_ref(body: bytes) -> str:
    try:
        event = json.loads(body)
    except (ValueError, RecursionError):
        return ""
    if (
        not isinstance(event, dict)
        or event.get("success") is not True
        or event.get("event") != "payment.completed"
        or event.get("mode") != "live"
        or event.get("status") != "PAID"
    ):
        return ""
    return invoice_ref(event.get("invoice_id"))


async def schedule_inquiry(session: AsyncSession, tenant_key: int, body: bytes) -> bool:
    """Acknowledge duplicates and unknown invoices identically. Never approve here."""
    ref = _event_ref(body)
    if not ref or not 0 <= tenant_key < 2**31:
        logger.info("Invalid BluPal notification")
        return False
    now = datetime.now(timezone.utc)
    await session.execute(
        update(PaymentSettlement)
        .where(
            PaymentSettlement.tenant_key == tenant_key,
            PaymentSettlement.shop_owner_id == (tenant_key or None),
            PaymentSettlement.provider == "blupal",
            PaymentSettlement.channel == CHANNEL_PSP,
            PaymentSettlement.external_ref == ref,
            PaymentSettlement.status == SettlementStatus.AWAITING.value,
            PaymentSettlement.created_at >= now - PSP_POLL_WINDOW,
            PaymentSettlement.next_check_at > now,
        )
        .values(next_check_at=now)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    logger.info("BluPal notification received tenant=%s", tenant_key)
    return True
