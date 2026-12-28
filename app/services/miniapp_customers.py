"""The customers of a shop inside the Mini App: the list, one person's card and what the viewer may do there.

The words, tags and numbers are the web panel's own (``users_page``, ``customer_row``, ``user_card``); this module only
shapes them for the phone. Every read is limited to the shop of the signed-in staff member.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser
from app.services.account_hold_actions import customer_hold_rows, customer_hold_scope
from app.services.color_tags import color_tags_for_ui, normalize_color_filter
from app.services.customer_list import WEB_DEFAULT_SORT, WEB_SORT_OPTIONS
from app.services.customer_row import Mark, ServiceLine, customer_row
from app.services.formatting import customer_name
from app.services.miniapp_shop import MiniScope
from app.services.miniapp_staff import MiniStaff, StaffDenied, mini_staff
from app.services.miniapp_staff_actor import desk_staff
from app.services.person_tags import tags_for_ids, tags_of
from app.services.platform_identity import deliverable_telegram_id, is_explicit_owner_staff
from app.services.reseller_wallet import load_reseller_profile
from app.services.shop_customer_block import CUSTOMERS_BLOCK_PERMISSION, shop_block_state
from app.services.shop_manual_adjust import ManualAdjustError, adjustable_customer
from app.services.shop_membership import assert_customer_in_staff_scope
from app.services.shop_points_adjust import POINTS_ADJUST_PERMISSION
from app.services.shop_scope import ShopScopeError
from app.services.shop_wallet_adjust import WALLET_ADJUST_PERMISSION
from app.services.user_card import USER_CARD_PERMISSION, build_user_card, can_open_user_card
from app.services.users import is_protected_admin
from app.services.users_ops import UserOpsRow, normalize_users_filter
from app.services.users_page import UsersPageQuery, load_users_page, parse_page, parse_web_sort

SEARCH_MAX = 64
SERVICES_PERMISSION = "customer_services"
ORDERS_PERMISSION = "orders"
CUSTOMER_NOT_FOUND = "کاربر پیدا نشد"
FILTER_LABELS = (
    ("all", "همه"), ("expiring", "نزدیک پایان"), ("low_volume", "حجم کم"), ("no_service", "بدون سرویس"),
    ("blocked", "مسدود"), ("alerts", "دارای اعلان"),
)


class NotInShop(LookupError):
    """No such record among this shop's; the text does not reveal that it exists elsewhere."""


@dataclass(frozen=True, slots=True)
class CustomerRights:
    """What the viewer is offered on the card; every action checks its own right again."""

    message: bool = False
    services: bool = False
    wallet: bool = False
    points: bool = False
    block: bool = False
    disable: bool = False
    assign: bool = False
    orders: bool = False


async def tag_customers(session: AsyncSession, user: BotUser, scope: MiniScope, items: list[dict[str, Any]]) -> None:
    """Write beside each row's customer the tags the panel's lists show; without an office there are none."""
    try:
        staff = await desk_staff(session, await mini_staff(session, user, scope))
    except StaffDenied:
        return
    tags = await tags_for_ids(session, staff, [item["customer_id"] for item in items])
    for item in items:
        item["tags"] = [mark.as_item() for mark in tags.get(int(item["customer_id"]), [])]


def _line_value(line: ServiceLine) -> dict[str, str]:
    """The figure and its unit apart: the list writes only the figure large, and a word («تمام شده») small."""
    return {"amount": line.amount, "unit": line.unit, "tone": line.tone}


def _row_item(row: UserOpsRow, marks: list[Mark], now: datetime) -> dict[str, Any]:
    words = customer_row(row, marks=marks, now=now)
    detail = " · ".join(part for part in (words.lead, words.line.detail.text) if part)
    return {
        "id": int(row.user.id), "name": customer_name(row.user), "tags": [mark.as_item() for mark in marks],
        "detail": detail, "detail_tone": words.line.detail.tone, **_line_value(words.line),
    }


async def customers_page(
    session: AsyncSession, who: MiniStaff, *, search: str, filter_key: str, color: str, sort: str, page: str
) -> dict[str, Any]:
    """One page of the customers with the filter counts, in the panel's order and words."""
    who.require(USER_CARD_PERMISSION)
    staff = await desk_staff(session, who)
    chosen_color = normalize_color_filter(color) if can_open_user_card(staff) else None
    found = await load_users_page(session, UsersPageQuery(
        shop_id=who.shop_id, search=" ".join(search.split())[:SEARCH_MAX], filter_key=normalize_users_filter(filter_key),
        color=chosen_color, sort=parse_web_sort(sort or WEB_DEFAULT_SORT), page=parse_page(page),
    ))
    tags = await tags_of(session, staff, [row.user for row in found.rows])
    now = datetime.now(timezone.utc)
    return {
        "items": [_row_item(row, tags.get(int(row.user.id), []), now) for row in found.rows],
        "total": found.total, "page": found.page, "has_more": found.has_next,
        "filter": found.filter_key, "color": chosen_color or "", "sort": found.sort,
        "filters": [
            {"id": key, "label": label, "count": found.counts.get("total" if key == "all" else key)}
            for key, label in FILTER_LABELS
        ],
        "colors": [{"id": tag["key"], "label": tag["title_fa"]} for tag in color_tags_for_ui()],
        "sorts": [{"id": option.code, "label": option.label} for option in WEB_SORT_OPTIONS],
    }


async def scoped_customer(session: AsyncSession, staff: dict, customer_id: int) -> BotUser:
    """The person when they are a customer of this staff member's shop; ``NotInShop`` otherwise."""
    user = await session.get(BotUser, int(customer_id))
    if user is None:
        raise NotInShop(CUSTOMER_NOT_FOUND)
    try:
        await assert_customer_in_staff_scope(session, staff, user)
    except ShopScopeError:
        raise NotInShop(CUSTOMER_NOT_FOUND) from None
    return user


async def _is_adjustable(session: AsyncSession, who: MiniStaff, user: BotUser) -> bool:
    if who.shop_id is None:
        return True
    try:
        await adjustable_customer(session, who.shop_id, int(user.id))
    except ManualAdjustError:
        return False
    return True


async def _rights(session: AsyncSession, who: MiniStaff, staff: dict, user: BotUser) -> CustomerRights:
    is_owner = is_explicit_owner_staff(staff)
    theirs = await _is_adjustable(session, who, user)
    is_open = not is_protected_admin(user)
    return CustomerRights(
        message=not user.is_blocked and deliverable_telegram_id(user.telegram_id) is not None,
        services=who.can(SERVICES_PERMISSION),
        wallet=theirs and (is_owner or who.can(WALLET_ADJUST_PERMISSION)),
        points=theirs and (is_owner or who.can(POINTS_ADJUST_PERMISSION)),
        block=theirs and is_open and (is_owner or who.can(CUSTOMERS_BLOCK_PERMISSION)),
        disable=theirs and is_open and customer_hold_scope(staff) is not None,
        assign=who.can(SERVICES_PERMISSION),
        orders=who.can(ORDERS_PERMISSION),
    )


async def _state(session: AsyncSession, who: MiniStaff, staff: dict, user: BotUser) -> dict[str, Any]:
    """Whether this viewer's shop shut the person out, and whether the viewer may open the account again."""
    hold = (await customer_hold_rows(session, staff, [int(user.id)])).get(int(user.id))
    blocked = bool(user.is_blocked)
    if who.shop_id is not None:
        blocked = (await shop_block_state(session, int(user.id), who.shop_id))[0]
    return {
        "blocked": blocked, "held": hold is not None, "hold_status": hold.status if hold else "",
        "releasable": bool(hold and hold.releasable),
    }


async def customer_card(session: AsyncSession, who: MiniStaff, customer_id: int) -> dict[str, Any]:
    """The card of one customer: purse, points, services and orders of this shop alone."""
    who.require(USER_CARD_PERMISSION)
    staff = await desk_staff(session, who)
    user = await scoped_customer(session, staff, customer_id)
    card = await build_user_card(session, user, shop_id=who.shop_id, show_private_marks=True)
    rights = await _rights(session, who, staff, user)
    is_reseller = who.shop_id is None and await load_reseller_profile(session, int(user.id)) is not None
    services = [
        {
            "id": summary.id, "name": summary.pg_username or summary.label, "plan": summary.plan_name,
            "detail": line.detail.text, "detail_tone": line.detail.tone, **_line_value(line),
        }
        for summary, line in zip(card.services, card.lines, strict=True)
    ] if rights.services else []
    return {
        "id": int(user.id), "name": customer_name(user), "username": user.username or "",
        "telegram_id": str(deliverable_telegram_id(user.telegram_id) or ""), "joined": card.joined,
        "tags": [mark.as_item() for mark in (await tags_of(session, staff, [user])).get(int(user.id), [])],
        "wallet": card.wallet_balance, "points": card.points_balance, "is_reseller": is_reseller,
        "paid_total": card.paid_total, "paid_count": card.paid_count, "services": services,
        "service_count": len(card.services), "rights": asdict(rights), "state": await _state(session, who, staff, user),
    }
