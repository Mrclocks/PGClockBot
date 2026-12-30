"""Keep the link saved on a service one that opens today, by reading the panel; nothing is revoked here.

The customer's card, link and QR all start from the saved link. ``ensure_saved_links`` gives a service that
was saved without a readable link the one the panel has. ``refresh_saved_link`` runs when a link is about to
be handed out: a link at an old address moves to the current one, and a link revoked straight on the panel
is replaced. A link that still works keeps its token, because the panel makes another token on every read
and the customer's link must not change each time it is shown.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import set_committed_value

from app.db.models import UserService
from app.services.db_safe import rollback_quiet
from app.services.panel_identity import for_service
from app.services.pasarguard import PasarGuardError, extract_sub_token, get_pg, get_pg_for_reseller, is_pg_not_found
from app.services.service_link_address import link_address, link_at_panel_address
from app.services.service_live_info import LINK_REFUSED_CODE, STORED_QUOTA_FALLBACK_CODES
from app.services.service_scope import service_shop_id
from app.services.subscription_link_store import LinkScope, PanelLink, forget_old_links, panel_link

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
    return for_service(await get_pg_for_reseller(session, shop_id) if shop_id else get_pg(), service)


async def _read_link(pg: Any, service: UserService) -> PanelLink | None:
    user = await asyncio.wait_for(
        pg.get_user_by_id(int(service.pg_user_id), use_cache=False), timeout=READ_TIMEOUT_SECONDS
    )
    if not isinstance(user, dict):
        return None
    return panel_link(user)


async def _store(session: AsyncSession, service: UserService, link: PanelLink, *, revoked: bool = False) -> bool:
    """Save the link only while the row still holds the link that was read; ``revoked`` closes its old addresses.

    ``service`` then shows what the row holds. False when the service was handed to another customer while the
    panel was read: the row's link is theirs, so it is not loaded for the customer who asked.
    """
    owner = UserService.bot_user_id == int(service.bot_user_id)
    result = await session.execute(
        update(UserService)
        .where(
            UserService.id == int(service.id),
            owner,
            UserService.pg_user_id == int(service.pg_user_id),
            UserService.subscription_url.is_not_distinct_from(service.subscription_url),
            UserService.subscription_token.is_not_distinct_from(service.subscription_token),
        )
        .values(subscription_url=link.url, subscription_token=link.token)
        .execution_options(synchronize_session=False)
    )
    if revoked and result.rowcount:
        await forget_old_links(session, [int(service.pg_user_id)], scope=LinkScope(shop_id=service.shop_id))
    await session.commit()
    saved = (await session.execute(
        select(UserService.subscription_url, UserService.subscription_token).where(UserService.id == int(service.id), owner)
    )).first()
    if saved is None:
        return False
    set_committed_value(service, "subscription_url", saved.subscription_url)
    set_committed_value(service, "subscription_token", saved.subscription_token)
    return True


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


@dataclass(frozen=True, slots=True)
class _Change:
    link: PanelLink
    revoked: bool


async def _is_refused(pg: Any, url: str, token: str) -> bool:
    """True only for the panel's own 404; a slow or failing panel proves nothing about the link."""
    try:
        await pg.subscription_info(token, subscription_url=url)
    except (PasarGuardError, httpx.HTTPError) as exc:
        return is_pg_not_found(exc)
    return False


async def _find_change(pg: Any, service: UserService, *, saved_opens: bool) -> _Change | None:
    """What the saved link should become, or None when it is right as it is."""
    saved_url, token = str(service.subscription_url or ""), extract_sub_token(service.subscription_url)
    user = await pg.get_user_by_id(int(service.pg_user_id), use_cache=saved_opens)
    fresh = panel_link(user) if isinstance(user, dict) else None
    if fresh is None or token is None:
        return None
    moved_url = link_at_panel_address(saved_url, user)
    url = moved_url or saved_url
    # A 404 can also mean this server does not serve subscriptions, so the fresh link has to open there.
    if not saved_opens and await _is_refused(pg, url, token):
        fresh_url = f"{link_address(url)}/{quote(fresh.token, safe='')}"
        if link_address(url) and not await _is_refused(pg, fresh_url, fresh.token):
            return _Change(PanelLink(fresh_url, fresh.token), revoked=True)
    return _Change(PanelLink(moved_url, token), revoked=False) if moved_url else None


async def refresh_saved_link(
    session: AsyncSession, service: UserService, *, info: Mapping[str, Any] | None = None
) -> bool:
    """Bring the saved link up to date before it is shown; True when it changed.

    ``info`` is the subscription answer the caller already read with the saved link: it tells whether the link
    opens, and a panel that did not answer is not asked again. A failure is logged and keeps the saved link.
    """
    if not service.pg_user_id or (info or {}).get("error_code") in STORED_QUOTA_FALLBACK_CODES:
        return False
    if lacks_link(service):
        await ensure_saved_link(session, service)
        return not lacks_link(service)
    saved_opens = info is not None and info.get("error_code") != LINK_REFUSED_CODE
    try:
        pg = await _panel_client(session, service)
        # No transaction stays open across the panel calls.
        await session.commit()
        change = await asyncio.wait_for(
            _find_change(pg, service, saved_opens=saved_opens), timeout=READ_TIMEOUT_SECONDS
        )
        if change is None:
            return False
        return await _store(session, service, change.link, revoked=change.revoked)
    except CLIENT_ERRORS:
        logger.warning("subscription link not refreshed service=%s", service.id, exc_info=True)
        return False
    except SQLAlchemyError:
        logger.warning("refreshed subscription link not saved", exc_info=True)
        await rollback_quiet(session)
        await session.refresh(service)
        return False
