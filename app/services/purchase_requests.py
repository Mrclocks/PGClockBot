"""One order per purchase request of the Mini App, however often the request arrives.

The page makes a random key for one purchase and sends it again when an answer is lost. The first request
stores the key on its order; every later one finds that order instead of buying again. The key only ever
finds an order of the same buyer, shop and plan.
"""

from __future__ import annotations

import logging
import string

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, OrderStatus
from app.services import orders
from app.services.db_safe import rollback_quiet
from app.services.trial_claims import is_trial_order

logger = logging.getLogger(__name__)

KEY_LENGTH = 32
INVALID_KEY = "شناسه درخواست خرید نامعتبر است"
IN_PROGRESS = "این خرید در حال انجام است؛ چند لحظه بعد سرویس‌ها را ببینید."
CLOSED = "سفارش این خرید بسته شده است؛ دوباره خرید را بزنید."

_IN_PROGRESS_STATUSES = frozenset(
    {OrderStatus.PAID.value, OrderStatus.DELIVERING.value, OrderStatus.AWAITING_APPROVAL.value}
)


class PurchaseInProgress(ValueError):
    """The same purchase is already paid and being delivered (Persian, safe to show)."""

    def __init__(self) -> None:
        super().__init__(IN_PROGRESS)


def parse_purchase_key(raw: object) -> str | None:
    """None for a page opened before keys existed; its purchase is made as before."""
    if raw is None:
        return None
    if not isinstance(raw, str) or len(raw) != KEY_LENGTH or any(char not in string.hexdigits for char in raw):
        raise ValueError(INVALID_KEY)
    return raw.lower()


async def find_purchase(
    session: AsyncSession, *, key: str | None, user_id: int, shop_id: int | None, plan_id: int
) -> Order | None:
    """The order this request already made, delivered or still payable; None when it is a new purchase."""
    if key is None:
        return None
    order = await session.scalar(
        select(Order).where(Order.user_id == int(user_id), Order.purchase_request_key == key)
        .execution_options(populate_existing=True)
    )
    if order is None:
        return None
    if (order.reseller_id, order.plan_id) != (shop_id, int(plan_id)):
        raise ValueError(INVALID_KEY)
    if order.status in _IN_PROGRESS_STATUSES:
        # Paid once already: a second delivery beside the first could undo it.
        raise PurchaseInProgress()
    if order.status == OrderStatus.CANCELLED.value:
        raise ValueError(CLOSED)
    return order


async def close_failed_trial(session: AsyncSession, order_id: int) -> None:
    """Cancel a trial order whose delivery did not happen, so its customer can take the trial again.

    A trial has nothing to pay later. Left open, its order would keep the customer's one trial while no
    screen offers to finish it. An order that is being delivered or waits for staff is not touched.
    """
    await rollback_quiet(session)
    order = await session.get(Order, order_id, populate_existing=True)
    if order is None or order.status != OrderStatus.PENDING.value or not await is_trial_order(session, order):
        return
    try:
        await orders.cancel_order(session, order, note="trial delivery failed")
    except ValueError:
        # A repeat of this purchase took the order in between; it settles the order itself.
        logger.debug("failed trial order %s was taken by another request", order_id, exc_info=True)


async def create_purchase(
    session: AsyncSession, *, key: str | None, user_id: int, shop_id: int | None, plan_id: int,
    expected_price: int | None,
) -> Order:
    """Create the order, or return the one a request with the same key made at the same moment.

    A repeat that lost the race has rolled the session back, so the caller reads its rows again.
    """
    try:
        return await orders.create_order(
            session, user_id=user_id, plan_id=plan_id, expected_price=expected_price, request_key=key
        )
    except (IntegrityError, ValueError):
        # Besides the key itself, a trial's single claim or a code's last use may be what the twin took.
        if key is None:
            raise
        await rollback_quiet(session)
        made = await find_purchase(session, key=key, user_id=user_id, shop_id=shop_id, plan_id=plan_id)
        if made is None:
            raise
        return made
