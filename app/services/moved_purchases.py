"""Purchases a customer made in the bot this shop was moved from.

Whoever asks «is this the customer's first purchase» has to count them, or an old customer and the person who
invited them would get the gifts of a first purchase a second time.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus
from app.services.bot_migration.note_prefixes import ADDON_NOTE_PREFIX, PURCHASE_NOTE_PREFIX, RENEWAL_NOTE_PREFIX, UNPRICED_NOTE_PREFIX

_MOVED = (PURCHASE_NOTE_PREFIX, RENEWAL_NOTE_PREFIX, ADDON_NOTE_PREFIX, UNPRICED_NOTE_PREFIX)


def is_unpriced_purchase() -> ColumnElement[bool]:
    """Bought for a price the old bot never kept; its amount is 0, which elsewhere means a free order."""
    return Order.note.startswith(UNPRICED_NOTE_PREFIX, autoescape=True)


async def bought_in_old_bot(session: AsyncSession, user_id: int, shop_id: int | None) -> bool:
    shop = Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == shop_id
    found = await session.scalar(
        select(Order.id).where(
            Order.user_id == user_id, shop, Order.status == OrderStatus.DELIVERED.value,
            or_(*(Order.note.startswith(prefix, autoescape=True) for prefix in _MOVED)),
        ).limit(1)
    )
    return found is not None
