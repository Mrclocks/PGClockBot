"""Give a service that was saved without a readable subscription link the link the panel has for it.

The customer's card, link and QR all start from the saved link. When none was saved, the panel user is
read by its id and its current link is stored. Nothing is revoked, and a service that already has a
readable link is never read or written here, so links customers use stay as they are.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from typing import Any

import httpx
from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.services.db_safe import rollback_quiet
from app.services.pasarguard import PasarGuardError, extract_sub_token, get_pg, get_pg_for_reseller
from app.services.service_scope import service_shop_id
from app.services.subscription_link_store import PanelLink, panel_link

logger = logging.getLogger(__name__)

READ_TIMEOUT_SECONDS = 5.0
READ_CONCURRENCY = 4
# ValueError: the shop that sold the service is not known, so no panel account may be used for it.
CLIENT_ERRORS = (PasarGuardError, httpx.HTTPError, asyncio.TimeoutError, ValueError)


def lacks_link(service: UserService) -> bool:
    """Whether the service has a panel user but no saved link a token can be read from."""
    if extract_sub_token(service.subscription_url) or (service.subscription_token or "").strip():
        return False
    return bool(service.pg_user_id)


async def _panel_client(session: AsyncSession, service: UserService) -> Any:
    shop_id = await service_shop_id(session, service)
    return await get_pg_for_reseller(session, shop_id) if shop_id else get_pg()


async def _read_link(pg: Any, service: UserService) -> PanelLink | None:
    user = await asyncio.wait_for(
        pg.get_user_by_id(int(service.pg_user_id), use_cache=False), timeout=READ_TIMEOUT_SECONDS
    )
    if not isinstance(user, dict):
        return None
    # After a panel is rebuilt the same id can belong to someone else; never hand out that link.
    if (user.get("username") or "").casefold() != (service.pg_username or "").casefold():
        logger.warning("link not repaired: panel user has another name service=%s", service.id)
        return None
    return panel_link(user)


async def _store(session: AsyncSession, service: UserService, link: PanelLink) -> None:
    """Save the link only while the row is still the one that was read without a link."""
    await session.execute(
        update(UserService)
        .where(
            UserService.id == int(service.id),
            UserService.pg_user_id == int(service.pg_user_id),
            UserService.subscription_url.is_not_distinct_from(service.subscription_url),
            UserService.subscription_token.is_not_distinct_from(service.subscription_token),
        )
        .values(subscription_url=link.url, subscription_token=link.token)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(service, ["subscription_url", "subscription_token"])


async def ensure_saved_links(session: AsyncSession, services: Sequence[UserService]) -> None:
    """Repair the services in ``services`` that lack a link; a failure is logged and leaves the row as it is."""
    targets = [service for service in services if lacks_link(service)]
    if not targets:
        return
    clients: list[tuple[UserService, Any]] = []
    for service in targets:
        try:
            clients.append((service, await _panel_client(session, service)))
        except CLIENT_ERRORS:
            logger.warning("no panel client to repair the link of service=%s", service.id, exc_info=True)
    # Ends the read of the shops' panel accounts: no transaction stays open across the panel calls.
    await session.commit()
    gate = asyncio.Semaphore(READ_CONCURRENCY)

    async def read(service: UserService, pg: Any) -> PanelLink | None:
        async with gate:
            try:
                return await _read_link(pg, service)
            except CLIENT_ERRORS:
                logger.warning("panel link not read for service=%s", service.id, exc_info=True)
                return None

    links = await asyncio.gather(*(read(service, pg) for service, pg in clients))
    for (service, _), link in zip(clients, links, strict=True):
        if link is None:
            continue
        try:
            await _store(session, service, link)
        except SQLAlchemyError:
            logger.warning("panel link not saved for service", exc_info=True)
            await rollback_quiet(session)
            return


async def ensure_saved_link(session: AsyncSession, service: UserService) -> None:
    await ensure_saved_links(session, [service])
