"""The Telegram customer behind each PasarGuard user of a list, and linking one that has none.

A subscription made straight on the panel has only a username. Here the list learns whose it is, and staff hand it to
a customer of their own shop; the panel is only read.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.customer_row import Mark
from app.services.pasarguard import PasarGuardError, get_pg
from app.services.person_tags import tags_of
from app.services.pg_user_scope import pg_user_owner_username
from app.services.service_import import allowed_admins
from app.services.service_import_assign import (
    KIND_USERNAME,
    NO_PERMISSION,
    AssignRequest,
    AssignResult,
    assign_existing_service,
    may_assign_existing_services,
    parse_lookup,
)
from app.services.service_import_config import read_settings
from app.services.shop_membership import shop_member_clause
from app.services.shop_scope import ShopScopeError, resolve_shop_scope_id
from app.services.telegram_target import find_target_user
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SubscriptionCustomer:
    user_id: int
    name: str
    marks: list[Mark] = field(default_factory=list)
    # Only a customer of the viewer's own shop has a card the viewer may open.
    is_own: bool = False


def _username(record: Mapping[str, Any]) -> str:
    return str(record.get("username") or "").strip().lower()


async def customers_of(
    session: AsyncSession, staff: dict, records: Iterable[Mapping[str, Any]]
) -> dict[str, SubscriptionCustomer]:
    """Who holds each panel user, by lower-case username; a shop sees only the services of its own customers."""
    names = {name for name in map(_username, records) if name}
    try:
        scope = resolve_shop_scope_id(staff)
    except ShopScopeError:
        return {}
    if not names:
        return {}
    username = func.lower(UserService.pg_username)
    query = (
        select(username, UserService.shop_id, BotUser)
        .join(BotUser, BotUser.id == UserService.bot_user_id)
        .where(username.in_(names))
        .order_by(UserService.id)
    )
    if scope is not None:
        query = query.where(UserService.shop_id == scope)
    rows = (await session.execute(query)).all()
    marks = await tags_of(session, staff, [user for _name, _shop, user in rows])
    return {
        name: SubscriptionCustomer(
            user_id=int(user.id), name=str(user.full_name or user.username or user.telegram_id),
            marks=marks.get(int(user.id), []), is_own=(shop_id or None) == scope,
        )
        for name, shop_id, user in rows
    }


async def linkable_usernames(
    session: AsyncSession, staff: dict, records: Iterable[Mapping[str, Any]], linked: Iterable[str]
) -> frozenset[str]:
    """Users of the list that ``staff`` may hand to a customer: nobody has them, and their admin is the shop's own."""
    records = list(records)
    if not records or not may_assign_existing_services(staff):
        return frozenset()
    free = {_username(record): pg_user_owner_username(record) for record in records if _username(record)}
    for name in linked:
        free.pop(name, None)
    try:
        scope = resolve_shop_scope_id(staff)
    except ShopScopeError:
        return frozenset()
    if scope is None and free:
        # The platform never takes over the users of a shop's admin.
        config = read_settings(await get_all_settings(session, reseller_id=None))
        try:
            admins = await allowed_admins(session, get_pg(), None, config)
        except (PasarGuardError, httpx.HTTPError, TimeoutError):
            logger.warning("reading the admins whose users can be linked failed", exc_info=True)
            return frozenset()
        free = {name: owner for name, owner in free.items() if owner in admins}
    return frozenset(free)


async def link_to_customer(
    session: AsyncSession, staff: dict, record: Mapping[str, Any], *, customer: str, reason: str, notify_customer: bool
) -> tuple[BotUser, AssignResult]:
    """Hand ``record``, a user the caller checked to be within reach, to the customer staff named.

    ``ValueError``, ``PermissionError`` and ``ShopScopeError`` carry a message that is safe to show. Safe to repeat.
    """
    if not may_assign_existing_services(staff):
        raise PermissionError(NO_PERMISSION)
    user = await find_target_user(session, customer, scope=shop_member_clause(resolve_shop_scope_id(staff)))
    request = AssignRequest(
        lookup=parse_lookup(KIND_USERNAME, record.get("username")), expected_panel_user_id=int(record["id"]),
        reason=reason, notify_customer=notify_customer,
    )
    return user, await assign_existing_service(session, staff=staff, user=user, request=request)
