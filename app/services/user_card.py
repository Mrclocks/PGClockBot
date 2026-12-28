"""The staff user card: one customer's account and services, seen from one shop.

Everything is read from the local database (no PasarGuard call), and every figure is
limited to the staff's shop: its purse, its orders and its services. The risk tag is
shown only to the shop that may read the person's private marks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus
from app.services.account_hold_actions import ShopHoldRow, customer_hold_rows, customer_hold_scope
from app.services.authz import authz_from_staff, can_shop
from app.services.bot_user_admin import customer_service_actions, load_user_services
from app.services.color_tags import ColorTag, color_tag_meta
from app.services.customer_marks import marks_of
from app.services.customer_row import ServiceLine, service_lines
from app.services.date_display import format_date
from app.services.loyalty import points_balance
from app.services.platform_identity import is_explicit_owner_staff
from app.services.users import is_protected_admin
from app.services.users_ops import ServiceSummary, build_user_ops_row
from app.services.users_quick import can_quick_renew
from app.services.wallet import get_wallet_balance

# The card and its message form are part of the users list, so they need its right.
USER_CARD_PERMISSION = "dashboard"
DEFAULT_CARD_PAGE = "users"
# Panel pages whose tables open the card from a customer's name, and the page the card's message form returns to.
USER_CARD_PAGES: dict[str, str] = {
    "users": "/users",
    "subscriptions": "/pg/users",
    "resellers": "/resellers",
    "finance": "/finance",
    "tickets": "/tickets",
    "trials": "/trial-users",
    "cleanup": "/service-cleanup",
    "applications": "/resellers/applications",
    "child_requests": "/resellers/child-requests",
    "loyalty": "/loyalty",
    "gifts": "/referral-gifts",
}

PAID_ORDER_STATUSES = (
    OrderStatus.PAID.value,
    OrderStatus.DELIVERING.value,
    OrderStatus.DELIVERED.value,
)


def can_open_user_card(staff: dict | None) -> bool:
    """Whether a customer's name in a panel table should open the card for this staff member."""
    return bool(staff) and can_shop(authz_from_staff(staff), USER_CARD_PERMISSION)


def user_card_page(opened_from: str | None) -> str:
    """The known page a card was opened from; anything else counts as the users list."""
    page = str(opened_from or "")
    return page if page in USER_CARD_PAGES else DEFAULT_CARD_PAGE


@dataclass(slots=True)
class UserCard:
    user: BotUser
    wallet_balance: int
    points_balance: int
    paid_total: int
    paid_count: int
    joined: str
    risk_tag: ColorTag | None
    services: list[ServiceSummary] = field(default_factory=list)
    # The same services in words, in the same order.
    lines: list[ServiceLine] = field(default_factory=list)
    renewable_ids: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class UserCardRights:
    """What the viewer may do from the card; every route checks its own right again."""

    can_renew: bool = False
    can_hold: bool = False
    can_block: bool = False
    can_delete: bool = False
    # The words of the hold question: the owner switches the whole account off, a shop only its own part.
    is_platform: bool = False
    hold: ShopHoldRow | None = None


async def user_card_rights(session: AsyncSession, staff: dict[str, Any], user: BotUser) -> UserCardRights:
    """The card's sensitive actions for ``staff``; the same whichever page the card was opened from."""
    is_owner = is_explicit_owner_staff(staff)
    is_protected = is_protected_admin(user)
    holds = await customer_hold_rows(session, staff, [int(user.id)])
    return UserCardRights(
        can_renew=bool(customer_service_actions(staff).get("update")),
        can_hold=customer_hold_scope(staff) is not None and not is_protected,
        can_block=is_owner and not is_protected,
        can_delete=is_owner and not is_protected,
        is_platform=is_owner,
        hold=holds.get(int(user.id)),
    )


def _joined_text(created_at: datetime | None) -> str:
    return format_date(created_at) if created_at else ""


async def _paid_orders(session: AsyncSession, user_id: int, shop_id: int | None) -> tuple[int, int]:
    shop = Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == int(shop_id)
    total, count = (
        await session.execute(
            select(func.coalesce(func.sum(Order.amount), 0), func.count(Order.id)).where(
                Order.user_id == int(user_id),
                shop,
                Order.status.in_(PAID_ORDER_STATUSES),
            )
        )
    ).one()
    return int(total or 0), int(count or 0)


async def build_user_card(
    session: AsyncSession,
    user: BotUser,
    *,
    shop_id: int | None,
    show_private_marks: bool,
) -> UserCard:
    """The card for ``user`` as the shop ``shop_id`` (None = platform) sees them.

    The caller has already checked that the user is in the staff's scope.
    """
    services = await load_user_services(session, int(user.id), shop_id=shop_id)
    row = build_user_ops_row(user, services)
    paid_total, paid_count = await _paid_orders(session, int(user.id), shop_id)
    return UserCard(
        user=user,
        wallet_balance=await get_wallet_balance(session, user, shop_id=shop_id),
        points_balance=await points_balance(session, user, shop_id),
        paid_total=paid_total,
        paid_count=paid_count,
        joined=_joined_text(user.created_at),
        risk_tag=color_tag_meta((await marks_of(session, shop_id, user)).tag) if show_private_marks else None,
        services=row.services,
        lines=service_lines(row, now=datetime.now(timezone.utc)),
        renewable_ids=frozenset(int(service.id) for service in row.records if can_quick_renew(service)),
    )
