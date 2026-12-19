"""Checks that run before a card-to-card gateway switch is saved, and their setup guides.

The web payment tab, the owner bot and the shop bot all refuse the same switches for the
same reasons, so they share this table instead of naming each gateway.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import bbc_settlement, cardpay_settlement
from app.services.payment_providers import bezanbecard, cardpay

EnableCheck = Callable[..., Awaitable[str | None]]

# Switch key -> check(session, payload, *, reseller_id) returning the refusal text or None.
GATEWAY_ENABLE_CHECKS: dict[str, EnableCheck] = {
    bbc_settlement.ENABLED_KEY: bbc_settlement.bbc_enable_error,
    cardpay_settlement.ENABLED_KEY: cardpay_settlement.cardpay_enable_error,
}

# Bot settings sub-section id -> the setup guide shown above its fields.
GATEWAY_SETUP_HELP: dict[str, str] = {
    "bbc": bezanbecard.SETUP_HELP_HTML,
    "cardpay": cardpay.SETUP_HELP_HTML,
}


async def payment_tab_error(session: AsyncSession, payload: dict[str, str], *, reseller_id: int | None) -> str | None:
    """The first refusal for a saved payment tab, or None when every gateway may be saved as sent."""
    for check in GATEWAY_ENABLE_CHECKS.values():
        refusal = await check(session, payload, reseller_id=reseller_id)
        if refusal:
            return refusal
    return None
