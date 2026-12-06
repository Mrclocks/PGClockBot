"""Which of the customer's services an order changes, as a name staff and the customer recognise.

A customer with several services cannot tell renewals apart by plan alone, so reports name the
service (its PasarGuard username). The service is shown only when it belongs to the order's own
customer and shop; a mismatched note or a foreign row falls back to its bare id.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, UserService

RENEW_NOTE_PREFIX = "renew:"


def is_renewal_order(order: Order) -> bool:
    return (order.note or "").strip().startswith(RENEW_NOTE_PREFIX)


def renewal_service_id(order: Order) -> int | None:
    """The service a renewal order targets: ``renew:<id>`` or ``renew:<id>:auto``.

    When the order row also carries a ``service_id`` the two must agree, so a tampered or stale
    note never points the report at a different service.
    """
    note = (order.note or "").strip()
    if not note.startswith(RENEW_NOTE_PREFIX):
        return None
    head = note[len(RENEW_NOTE_PREFIX):].split(":", 1)[0]
    if not head.isdigit():
        return None
    note_id = int(head)
    if order.service_id is not None and int(order.service_id) != note_id:
        return None
    return note_id


def service_label(order: Order, service_id: int, service: UserService | None) -> str:
    """The service's username when it is the order's own, else ``#<id>``."""
    owned = (
        service is not None
        and int(service.id) == int(service_id)
        and int(service.bot_user_id) == int(order.user_id or 0)
        and (service.shop_id is None or service.shop_id == order.reseller_id)
    )
    name = (service.pg_username or "").strip() if owned else ""
    return name or f"#{int(service_id)}"


async def order_service_labels(session: AsyncSession, targets: list[tuple[Order, int]]) -> list[str]:
    """One label per (order, service id) pair, in the same order, from one query."""
    ids = {int(service_id) for _, service_id in targets}
    if not ids:
        return []
    rows = await session.scalars(select(UserService).where(UserService.id.in_(ids)))
    services = {int(svc.id): svc for svc in rows}
    return [service_label(order, sid, services.get(int(sid))) for order, sid in targets]


async def renewal_service_labels(session: AsyncSession, orders: list[Order]) -> dict[int, str]:
    """``order.id -> service name`` for the saved renewal orders among ``orders``."""
    targets = [
        (order, sid) for order in orders if order.id is not None and (sid := renewal_service_id(order)) is not None
    ]
    labels = await order_service_labels(session, targets)
    return {int(order.id): label for (order, _), label in zip(targets, labels, strict=True)}


async def renewal_service_label(session: AsyncSession, order: Order) -> str | None:
    sid = renewal_service_id(order)
    if sid is None:
        return None
    return (await order_service_labels(session, [(order, sid)]))[0]
