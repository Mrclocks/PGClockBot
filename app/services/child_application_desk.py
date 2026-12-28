"""What a representative sees of the requests made to its shop: the open ones first, then the closed ones."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, ResellerApplication, ResellerApplicationStatus, ResellerProfile
from app.services.child_application_decisions import cost_of, shop_application
from app.services.child_applications import waiting_count
from app.services.child_packages import own_profile
from app.services.list_query import build_list_pager, list_offset
from app.services.prepaid_shares import price_for_children
from app.services.resellers import RENEWAL_APPLICATION

PAGE_SIZE = 20
WAITING, PROVISIONING = ResellerApplicationStatus.AWAITING_APPROVAL.value, ResellerApplicationStatus.PROVISIONING.value
UNPAID = ResellerApplicationStatus.PENDING_PAYMENT.value
STATUS_LABELS = {
    WAITING: "منتظر تأیید شما", PROVISIONING: "در حال انجام", UNPAID: "منتظر پرداخت",
    ResellerApplicationStatus.APPROVED.value: "تأییدشده", ResellerApplicationStatus.REJECTED.value: "ردشده",
    ResellerApplicationStatus.CANCELLED.value: "لغوشده",
}
# What the representative can act on comes first, the oldest on top; closed ones follow, the latest on top.
_ORDER = case({WAITING: 0, PROVISIONING: 1, UNPAID: 2}, value=ResellerApplication.status, else_=3)
_WAITING_LONGEST = case((_ORDER < 3, ResellerApplication.id), else_=-ResellerApplication.id)


@dataclass(frozen=True, slots=True)
class RequestCard:
    """One request; ``cost`` is what approving it takes from the wallet of a representative that pays per gigabyte."""

    id: int
    buyer_id: int
    buyer_name: str
    buyer_handle: str
    status: str
    is_renewal: bool
    package: str
    gb: int
    users: int
    days: int
    amount: int
    wished_name: str
    problem: str
    created_at: datetime | None
    cost: int = 0

    @property
    def status_label(self) -> str:
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def can_approve(self) -> bool:
        return self.status == WAITING

    @property
    def can_reject(self) -> bool:
        return self.status in (WAITING, UNPAID)


@dataclass(frozen=True, slots=True)
class RequestPage:
    cards: list[RequestCard]
    pager: dict[str, Any]


def _card(app: ResellerApplication, buyer: BotUser, amount: int | None, cost: int) -> RequestCard:
    handle = f"@{buyer.username}" if buyer.username else str(buyer.telegram_id or "")
    return RequestCard(
        id=int(app.id), buyer_id=int(buyer.id), buyer_name=buyer.full_name or handle or f"#{buyer.id}", buyer_handle=handle,
        status=str(app.status), is_renewal=app.kind == RENEWAL_APPLICATION, package=app.agreed_name or "",
        gb=int(app.agreed_gb), users=int(app.agreed_users), days=int(app.agreed_days), amount=int(amount or 0),
        wished_name=app.requested_username or "", problem=app.last_error or "", created_at=app.created_at, cost=cost,
    )


async def _cost(session: AsyncSession, profile: ResellerProfile, app: ResellerApplication) -> int:
    return await cost_of(session, profile, app) if app.status == WAITING else 0


async def request_page(
    session: AsyncSession, staff: Mapping[str, Any] | None, *, page: int = 1, size: int = PAGE_SIZE
) -> RequestPage:
    """Every request to the signed-in representative."""
    profile = await own_profile(session, staff)
    mine = ResellerApplication.shop_id == int(profile.user_id)
    total = int(await session.scalar(select(func.count(ResellerApplication.id)).where(mine)) or 0)
    pager = build_list_pager(page=page, page_size=size, fetched=size, total=total)
    price = await price_for_children(session, profile)
    rows = await session.execute(
        select(ResellerApplication, BotUser, Order.amount)
        .join(BotUser, BotUser.id == ResellerApplication.user_id)
        .outerjoin(Order, Order.id == ResellerApplication.order_id)
        .where(mine).order_by(_ORDER, _WAITING_LONGEST).offset(list_offset(pager["page"], size)).limit(size)
    )
    return RequestPage([_card(app, buyer, amount, price * int(app.agreed_gb) if app.status == WAITING else 0) for app, buyer, amount in rows], pager)


async def own_waiting_count(session: AsyncSession, staff: Mapping[str, Any] | None) -> int:
    return await waiting_count(session, int((await own_profile(session, staff)).user_id))


async def request_card(session: AsyncSession, staff: Mapping[str, Any] | None, application_id: int) -> RequestCard:
    """One request to the signed-in representative, also when it is closed; ``ValueError`` for anybody else's."""
    profile = await own_profile(session, staff)
    app = await shop_application(session, int(profile.user_id), application_id)
    order = await session.get(Order, app.order_id) if app.order_id else None
    buyer = await session.get(BotUser, app.user_id)
    return _card(app, buyer, order.amount if order is not None else 0, await _cost(session, profile, app))
