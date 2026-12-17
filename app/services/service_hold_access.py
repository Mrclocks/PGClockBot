"""Who may turn which customer service off and back on, resolved from the signed-in staff.

- The platform owner: any service the bot sold.
- Shop staff holding ``services_disable``: services their own shop sold and, for a level-1 shop,
  services its own level-2 shops sold.

A hold is lifted by the owner, by the shop that placed it, or by the level-1 shop above that shop.
The service id always comes from the request, so every check here loads the service itself and
never trusts a shop id from a form.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import OrgPrincipal, ResellerProfile, ServiceHold, UserService
from app.services.authz import authz_from_staff, can_shop
from app.services.platform_identity import is_explicit_owner_staff
from app.services.principal_l2_lifecycle import (
    PrincipalLifecycleError,
    assert_level2_managed_by,
    load_management_actor,
)
from app.services.service_import import is_external_service
from app.services.shop_scope import shop_owner_id

SERVICES_DISABLE_PERMISSION = "services_disable"
PLATFORM_SCOPE = 0
DENIED = "دسترسی غیرفعال‌سازی سرویس ندارید"
NO_SERVICE = "سرویس یافت نشد"
NOT_HOLDABLE = "این سرویس را نمی‌توان غیرفعال کرد (لغو شده، بدون حساب پنل یا افزوده‌شده از بیرون ربات)"
NOT_YOUR_HOLD = "این سرویس را مالک یا فروشگاه دیگری غیرفعال کرده است"


@dataclass(frozen=True, slots=True)
class ServiceTarget:
    """A service this staff may act on, and the scope a hold they place is recorded under."""

    service: UserService
    placed_by_shop_id: int


def may_hold_services(staff: dict[str, Any] | None) -> bool:
    """Whether pages show the disable action at all; the action itself re-checks each service."""
    return is_explicit_owner_staff(staff) or can_shop(authz_from_staff(staff), SERVICES_DISABLE_PERMISSION)


def _actor_shop(staff: dict[str, Any] | None) -> int:
    """The staff's own shop when it holds the permission; raises ``PermissionError``."""
    if not can_shop(authz_from_staff(staff), SERVICES_DISABLE_PERMISSION):
        raise PermissionError(DENIED)
    shop_id = shop_owner_id(staff)
    if shop_id is None:
        raise PermissionError(DENIED)
    return int(shop_id)


async def _manages_subshop(session: AsyncSession, staff: dict[str, Any] | None, shop_user_id: int) -> bool:
    """True when ``shop_user_id`` is a level-2 shop directly under the staff's own level-1 shop."""
    principal_id = await session.scalar(
        select(OrgPrincipal.id)
        .join(ResellerProfile, OrgPrincipal.reseller_profile_id == ResellerProfile.id)
        .where(ResellerProfile.user_id == int(shop_user_id))
        .limit(1)
    )
    if principal_id is None:
        return False
    try:
        actor = await load_management_actor(session, staff)
        await assert_level2_managed_by(session, actor, int(principal_id))
    except PrincipalLifecycleError:
        return False
    return True


async def _assert_shop_reaches(session: AsyncSession, staff: dict[str, Any] | None, actor_shop: int,
                               service_shop: int | None) -> None:
    if service_shop is None:
        raise PermissionError(NO_SERVICE)
    if int(service_shop) == actor_shop:
        return
    if not await _manages_subshop(session, staff, int(service_shop)):
        raise PermissionError(NO_SERVICE)


async def service_target(session: AsyncSession, staff: dict[str, Any] | None, service_id: int) -> ServiceTarget:
    """The service when this staff may turn it off or on; raises ``PermissionError`` or ``ValueError``."""
    if isinstance(service_id, bool) or not isinstance(service_id, int) or service_id <= 0:
        raise ValueError(NO_SERVICE)
    owner = is_explicit_owner_staff(staff)
    actor_shop = PLATFORM_SCOPE if owner else _actor_shop(staff)
    service = await session.get(UserService, int(service_id))
    if service is None:
        raise ValueError(NO_SERVICE)
    if service.shop_needs_review:
        raise ValueError(NO_SERVICE)
    if not owner:
        await _assert_shop_reaches(session, staff, actor_shop, service.shop_id)
    return ServiceTarget(service, actor_shop)


def assert_holdable(service: UserService) -> None:
    """A service the bot sold and still has on the panel, not cancelled or being cancelled."""
    if (
        not service.pg_user_id or is_external_service(service) or service.is_cancelled
        or service.cancellation_pending or service.panel_missing_at is not None
    ):
        raise ValueError(NOT_HOLDABLE)


async def may_release(session: AsyncSession, staff: dict[str, Any] | None, hold: ServiceHold,
                      target: ServiceTarget) -> bool:
    """The owner, the shop that placed the hold, or the level-1 shop above it."""
    if is_explicit_owner_staff(staff):
        return True
    placed_by = int(hold.placed_by_shop_id)
    if placed_by == PLATFORM_SCOPE:
        return False
    if placed_by == int(target.placed_by_shop_id):
        return True
    return await _manages_subshop(session, staff, placed_by)


async def assert_may_release(session: AsyncSession, staff: dict[str, Any] | None, hold: ServiceHold,
                             target: ServiceTarget) -> None:
    if not await may_release(session, staff, hold, target):
        raise PermissionError(NOT_YOUR_HOLD)
