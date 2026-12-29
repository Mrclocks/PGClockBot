"""The address customers' subscription links have today, for the PasarGuard connection page.

The panel builds the links, so its domain and port are changed on PasarGuard and only shown here. They are
read from the newest service the platform sold; without one, or when the panel does not answer, nothing is
shown and the page opens as usual.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.services.panel_identity import for_service, still_on_panel
from app.services.pasarguard import PasarGuardError, get_pg, user_subscription_url
from app.services.service_link_address import link_address

logger = logging.getLogger(__name__)

READ_TIMEOUT_SECONDS = 2.5


@dataclass(frozen=True, slots=True)
class SubscriptionAddress:
    address: str
    # The panel answered with a path only, so links use the domain and port of PG_BASE_URL.
    is_panel_address: bool


async def current_subscription_address(session: AsyncSession) -> SubscriptionAddress | None:
    service = await session.scalar(
        select(UserService)
        .where(
            UserService.shop_id.is_(None), UserService.shop_needs_review.is_(False),
            UserService.pg_user_id.is_not(None), UserService.is_cancelled.is_(False), still_on_panel(),
        )
        .order_by(UserService.id.desc()).limit(1)
    )
    # No transaction stays open across the panel call.
    await session.commit()
    if service is None:
        return None
    try:
        record = await asyncio.wait_for(
            for_service(get_pg(), service).get_user_by_id(int(service.pg_user_id)), timeout=READ_TIMEOUT_SECONDS
        )
    except (PasarGuardError, httpx.HTTPError, asyncio.TimeoutError):
        logger.warning("subscription address not read from the panel", exc_info=True)
        return None
    if not isinstance(record, dict):
        return None
    address = link_address(user_subscription_url(record))
    if address is None:
        return None
    return SubscriptionAddress(address, str(record.get("subscription_url") or "").strip().startswith("/"))
