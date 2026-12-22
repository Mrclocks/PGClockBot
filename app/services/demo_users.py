"""Manage test customers and exclude their history from business reporting."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import BotUser
from app.services.authz import authz_from_staff, can_shop
from app.services.shop_scope import resolve_shop_scope_id

DEMO_USERS_PERMISSION = "demo_users"
MAX_BOT_USER_ID = 2**31 - 1
INVALID_STATE = "وضعیت کاربر دمو نامعتبر است"
NOT_FOUND = "کاربر در این فروشگاه یافت نشد"


def non_demo_customer(user_id: ColumnElement[int]) -> ColumnElement[bool]:
    """Keep historical rows; evaluate the customer's current reporting status."""
    customer = aliased(BotUser)
    return ~select(customer.id).where(
        customer.id == user_id, customer.is_demo.is_(True),
    ).exists()


def _customer_scope(staff: dict[str, Any], user_id: int) -> ColumnElement[bool]:
    """The customers this staff may mark: the platform's own, or one shop's."""
    if not can_shop(authz_from_staff(staff), DEMO_USERS_PERMISSION):
        raise PermissionError("دسترسی به مدیریت کاربران دمو ندارید")
    shop_id = resolve_shop_scope_id(staff)
    if type(user_id) is not int or not 0 < user_id <= MAX_BOT_USER_ID:
        raise ValueError(INVALID_STATE)
    return BotUser.reseller_id.is_(None) if shop_id is None else BotUser.reseller_id == shop_id


async def load_demo_candidate(session: AsyncSession, staff: dict[str, Any], user_id: int) -> BotUser:
    """The customer whose demo state this staff may see and change."""
    scope = _customer_scope(staff, user_id)
    user = await session.scalar(
        select(BotUser).where(BotUser.id == user_id, scope).execution_options(populate_existing=True)
    )
    if user is None:
        raise ValueError(NOT_FOUND)
    return user


async def set_demo_user(
    session: AsyncSession,
    staff: dict[str, Any],
    user_id: int,
    *,
    is_demo: bool,
) -> None:
    """Apply a desired state atomically within the authenticated staff's shop."""
    scope = _customer_scope(staff, user_id)
    if type(is_demo) is not bool:
        raise ValueError(INVALID_STATE)
    result = await session.execute(
        update(BotUser).where(BotUser.id == user_id, scope).values(is_demo=is_demo)
    )
    if result.rowcount != 1:
        raise ValueError(NOT_FOUND)
    await session.commit()
