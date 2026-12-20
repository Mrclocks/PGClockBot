"""How each service shows in the customer's «سرویس‌های من» list, from stored data only (no panel call).

The list must stay cheap on every tap, so the state comes from the quota cache the service card
refreshes (``quota_status``, ``quota_expire_at``) and the open freezes, never from the panel.
The cache can lag the panel by a few minutes; opening the service refreshes it.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.py_compat import StrEnum
from app.services.service_freeze import frozen_service_ids
from app.services.service_hold_guard import held_service_ids
from app.services.service_scope import list_customer_services

EXPIRING_WINDOW = timedelta(days=3)

INACTIVE_STYLE_ID = "svc_list_inactive"
HELD_STYLE_ID = "svc_list_held"
EXPIRING_STYLE_ID = "svc_list_expiring"
INACTIVE_RENEW_STYLE_ID = "svc_renew_inactive"


class ServiceListState(StrEnum):
    ACTIVE = "active"
    EXPIRING = "expiring"
    ON_HOLD = "on_hold"
    FROZEN = "frozen"
    CANCELLING = "cancelling"
    EXPIRED = "expired"
    VOLUME_FINISHED = "limited"
    DISABLED = "disabled"
    HELD = "held"
    CANCELLED = "cancelled"


STATE_MARKS: dict[ServiceListState, str] = {
    ServiceListState.ACTIVE: "🔹",
    ServiceListState.EXPIRING: "⚠️",
    ServiceListState.ON_HOLD: "⏳",
    ServiceListState.FROZEN: "⏸",
    ServiceListState.CANCELLING: "🕓",
    ServiceListState.EXPIRED: "⌛",
    ServiceListState.VOLUME_FINISHED: "📉",
    ServiceListState.DISABLED: "⛔",
    ServiceListState.HELD: "⛔",
    ServiceListState.CANCELLED: "🚫",
}

INACTIVE_STATES = frozenset(
    {
        ServiceListState.EXPIRED,
        ServiceListState.VOLUME_FINISHED,
        ServiceListState.DISABLED,
        ServiceListState.HELD,
        ServiceListState.CANCELLED,
    }
)

_PANEL_STATUS_STATES: dict[str, ServiceListState] = {
    "expired": ServiceListState.EXPIRED,
    "limited": ServiceListState.VOLUME_FINISHED,
    "disabled": ServiceListState.DISABLED,
    "on_hold": ServiceListState.ON_HOLD,
}


def _time_state(service: UserService, now: datetime) -> ServiceListState:
    """Active by status; the stored expiry still decides «expired» or «expiring soon»."""
    expire_at = getattr(service, "quota_expire_at", None) if getattr(service, "quota_synced_at", None) else None
    if expire_at is None:
        return ServiceListState.ACTIVE
    if expire_at <= now:
        return ServiceListState.EXPIRED
    if expire_at - now <= EXPIRING_WINDOW:
        return ServiceListState.EXPIRING
    return ServiceListState.ACTIVE


def service_list_state(
    service: UserService, *, now: datetime, frozen_ids: Collection[int] = (), held_ids: Collection[int] = ()
) -> ServiceListState:
    """The one state the list shows; a customer's own pause or cancellation outranks the panel status.

    Staff turning the service off outranks everything but cancellation: the panel status cached
    for the list can still say active until the next sync.

    Screen previews pass lightweight stand-ins that carry only ``id`` and ``pg_username``.
    """
    if getattr(service, "is_cancelled", False):
        return ServiceListState.CANCELLED
    if int(service.id) in held_ids:
        return ServiceListState.HELD
    if getattr(service, "cancellation_pending", False):
        return ServiceListState.CANCELLING
    if int(service.id) in frozen_ids:
        return ServiceListState.FROZEN
    status = (getattr(service, "quota_status", None) or "").strip().lower()
    by_status = _PANEL_STATUS_STATES.get(status)
    if by_status is not None:
        return by_status
    return _time_state(service, now)


def is_inactive(state: ServiceListState) -> bool:
    return state in INACTIVE_STATES


def order_for_service_list(
    services: Sequence[UserService], *, now: datetime, frozen_ids: Collection[int] = (), held_ids: Collection[int] = ()
) -> list[UserService]:
    """Usable services first and ended ones last, newest first inside each group."""
    def ended(service: UserService) -> bool:
        return is_inactive(service_list_state(service, now=now, frozen_ids=frozen_ids, held_ids=held_ids))

    return sorted(services, key=lambda s: (ended(s), -int(s.id)))


@dataclass(frozen=True, slots=True)
class ServiceListView:
    services: list[UserService]
    frozen_ids: frozenset[int]
    held_ids: frozenset[int] = frozenset()


async def load_service_list(session: AsyncSession, user_id: int, shop_id: int | None) -> ServiceListView:
    """The customer's services in ``shop_id`` in list order, with the paused and the held ones (three queries)."""
    services = await list_customer_services(session, user_id, shop_id, listed_only=True)
    ids = [int(s.id) for s in services]
    frozen_ids = await frozen_service_ids(session, ids)
    held_ids = await held_service_ids(session, ids)
    ordered = order_for_service_list(
        services, now=datetime.now(timezone.utc), frozen_ids=frozen_ids, held_ids=held_ids
    )
    return ServiceListView(services=ordered, frozen_ids=frozen_ids, held_ids=held_ids)


async def is_service_ended(session: AsyncSession, service: UserService) -> bool:
    """Whether the service card should push «تمدید» as its main action (same rule as the list)."""
    frozen_ids = await frozen_service_ids(session, [int(service.id)])
    state = service_list_state(service, now=datetime.now(timezone.utc), frozen_ids=frozen_ids)
    return is_inactive(state)
