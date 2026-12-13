"""Variza's signed webhook: the only confirmation of a Variza payment link.

Variza posts every event of an account to one address, so each shop gets its own
address, unguessable like BluPal's. An event is matched to an open settlement of that
shop by the link's slug, its signature is checked with the secret of the gateway row
that created the link, and only then does it settle through the PSP claim.
"""

from __future__ import annotations

import hmac
import json
import logging
from dataclasses import dataclass
from enum import Enum

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import PaymentSettlement
from app.services.payment_providers import variza
from app.services.payment_settlement import CHANNEL_PSP, settle_signed_psp_event
from app.services.psp_gateways import find_psp_gateway
from app.services.public_https import https_public_base
from app.services.security_policy import is_placeholder_secret
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

PROVIDER = "variza"
MAX_BODY_BYTES = 65536
_MAX_TENANT_KEY = 2**31


class WebhookOutcome(Enum):
    HANDLED = 200
    IGNORED = 202
    INVALID = 400
    FORBIDDEN = 401
    UNKNOWN = 404


@dataclass(frozen=True, slots=True)
class WebhookResult:
    outcome: WebhookOutcome
    settlement: PaymentSettlement | None = None


def _token(tenant_key: int) -> str:
    secret = get_settings().web_secret.strip()
    if not secret or is_placeholder_secret(secret):
        return ""
    payload = f"variza-webhook-v1:{tenant_key}".encode()
    return hmac.digest(secret.encode(), payload, "sha256").hex()


def webhook_url(tenant_key: int) -> str:
    """The address the shop registers in its Variza account; "" without a public HTTPS base."""
    base = https_public_base()
    token = _token(tenant_key)
    if not base or not token:
        return ""
    return f"{base}/payments/settlement/variza/{tenant_key}/webhook/{token}"


def valid_token(tenant_key: int, token: str) -> bool:
    if not 0 <= tenant_key < _MAX_TENANT_KEY or not token.isascii() or len(token) != 64:
        return False
    expected = _token(tenant_key)
    return bool(expected) and hmac.compare_digest(expected, token)


async def _settlement_for(session: AsyncSession, tenant_key: int, slug: str) -> PaymentSettlement | None:
    return await session.scalar(
        select(PaymentSettlement)
        .where(
            PaymentSettlement.tenant_key == tenant_key,
            PaymentSettlement.shop_owner_id == (tenant_key or None),
            PaymentSettlement.provider == PROVIDER,
            PaymentSettlement.channel == CHANNEL_PSP,
            PaymentSettlement.external_ref == slug,
        )
        .order_by(PaymentSettlement.id.desc())
        .limit(1)
    )


async def _signed_by_gateway(
    session: AsyncSession, settlement: PaymentSettlement, *, body: bytes, signature: str
) -> bool:
    ui = await get_all_settings(session, reseller_id=settlement.shop_owner_id)
    gateway = find_psp_gateway(ui, settlement.gateway_id)
    secret = (gateway.webhook_secret if gateway and gateway.provider == PROVIDER else "").strip()
    return variza.webhook_signature_valid(secret=secret, body=body, signature=signature)


async def handle_webhook(session: AsyncSession, *, tenant_key: int, body: bytes, signature: str) -> WebhookResult:
    """Settle the shop's settlement a signed ``payment.paid`` event names; nothing else changes."""
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return WebhookResult(WebhookOutcome.INVALID)
    slug = variza.event_slug(payload) if isinstance(payload, dict) else ""
    if not slug:
        return WebhookResult(WebhookOutcome.INVALID)
    settlement = await _settlement_for(session, tenant_key, slug)
    if settlement is None:
        logger.info("Variza webhook for an unknown link tenant=%s", tenant_key)
        return WebhookResult(WebhookOutcome.UNKNOWN)
    if not await _signed_by_gateway(session, settlement, body=body, signature=signature):
        logger.warning("Variza webhook signature rejected settlement=%s", settlement.id)
        return WebhookResult(WebhookOutcome.FORBIDDEN)
    verified = variza.paid_event_result(payload, slug=slug, amount=int(settlement.amount))
    if verified is None:
        return WebhookResult(WebhookOutcome.IGNORED, settlement)
    settled = await settle_signed_psp_event(
        session,
        provider=PROVIDER,
        settlement_id=int(settlement.id),
        reseller_id=settlement.shop_owner_id,
        verified=verified,
    )
    logger.info("Variza webhook handled settlement=%s status=%s", settled.id, settled.status)
    return WebhookResult(WebhookOutcome.HANDLED, settled)
