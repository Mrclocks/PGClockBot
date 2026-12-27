"""The representatives in the Mini App: the admin's resellers, and a level-1 reseller's own sub-representatives.

Read only: a reseller's purse and access are changed on their customer card, and permissions, packages and shares in
the web panel.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ResellerPlan, ResellerProfile, Role
from app.services.billing import is_payg
from app.services.bot_principal_identity import resolve_bot_org_principal
from app.services.customer_row import Mark
from app.services.formatting import customer_name
from app.services.gift_codes import utc
from app.services.miniapp_customers import NotInShop
from app.services.miniapp_finance import clean_search
from app.services.miniapp_staff import NO_PERMISSION, MiniStaff, StaffDenied
from app.services.miniapp_staff_actor import desk_staff
from app.services.org_principals import is_owner_principal
from app.services.pasarguard import get_pg
from app.services.payg_forgive import forgive_usage
from app.services.payg_usage_cap import clear_cap
from app.services.payg_usage_report import NOT_PAYG, mini_usage, usage_report
from app.services.person_tags import REPRESENTATIVE, tags_of
from app.services.pg_admin_subscription import get_subscription
from app.services.principal_lifecycle import PrincipalLifecycleError
from app.services.representative_desk import ChildCard, list_children
from app.services.representative_shares import total_of
from app.services.reseller_list import RESELLER_SORT_OPTIONS, ResellerRow, reseller_figures, reseller_page

PAGE_SIZE = 30
RESELLER_NOT_FOUND = "نماینده پیدا نشد"
CLOSED, SUSPENDED = "غیرفعال", "مسدود"


def _require_admin(who: MiniStaff) -> None:
    if not who.is_admin:
        raise StaffDenied(NO_PERMISSION)


def _iso(moment: datetime | None) -> str | None:
    return utc(moment).isoformat() if moment else None


def _state(profile: ResellerProfile | None) -> str:
    """What is wrong with the shop, or "" while it works."""
    if profile is None or not profile.is_active:
        return CLOSED
    return SUSPENDED if profile.billing_suspended_at else ""


async def _profiles(session: AsyncSession, user_ids: list[int]) -> dict[int, tuple[ResellerProfile, str]]:
    """Each reseller's shop with the name of its package, in one query."""
    found = await session.execute(
        select(ResellerProfile, ResellerPlan.name).outerjoin(ResellerPlan, ResellerPlan.id == ResellerProfile.plan_id)
        .where(ResellerProfile.user_id.in_(user_ids))
    )
    return {int(profile.user_id): (profile, plan or "") for profile, plan in found}


async def _tags(session: AsyncSession, who: MiniStaff, users: list[BotUser]) -> dict[int, list[Mark]]:
    """Everyone here is a representative, so that tag is left out, as in the panel's own list."""
    found = await tags_of(session, await desk_staff(session, who), users)
    return {user_id: [mark for mark in marks if mark.text != REPRESENTATIVE] for user_id, marks in found.items()}


def _row_item(row: ResellerRow, profile: ResellerProfile | None, plan: str, tags: list[Mark]) -> dict[str, Any]:
    state = _state(profile)
    # What is wrong with a shop stands beside its owner's name, before any other tag, as in the panel.
    marks = [Mark(state, "danger"), *tags] if state else tags
    return {
        "id": int(row.user.id), "name": customer_name(row.user), "tags": [mark.as_item() for mark in marks],
        "sub": plan or str(row.user.telegram_id or ""), "customers": row.customers, "sales": row.sales,
    }


async def resellers_page(session: AsyncSession, who: MiniStaff, *, sort: str, page: int, search: str = "") -> dict[str, Any]:
    _require_admin(who)
    found = await reseller_page(session, sort=sort, page=page - 1, size=PAGE_SIZE, search=clean_search(search))
    ids = [int(row.user.id) for row in found.rows]
    shops = await _profiles(session, ids) if ids else {}
    tags = await _tags(session, who, [row.user for row in found.rows])
    return {
        "items": [
            _row_item(row, *shops.get(int(row.user.id), (None, "")), tags.get(int(row.user.id), [])) for row in found.rows
        ],
        "total": found.total, "page": found.index + 1, "has_more": found.index + 1 < found.count, "sort": found.sort,
        "sorts": [{"id": option.code, "label": option.label} for option in RESELLER_SORT_OPTIONS],
    }


async def reseller_card(session: AsyncSession, who: MiniStaff, reseller_id: int) -> dict[str, Any]:
    """One reseller: their shop, their package and how much they sell."""
    _require_admin(who)
    user = await session.get(BotUser, int(reseller_id))
    if user is None or user.role != Role.RESELLER.value:
        raise NotInShop(RESELLER_NOT_FOUND)
    profile, plan = (await _profiles(session, [int(user.id)])).get(int(user.id), (None, ""))
    figures = await reseller_figures(session, int(user.id))
    username = (profile.pg_admin_username or "").strip() if profile else ""
    package = await get_subscription(session, username) if username else None
    share = total_of(package)
    tags = await _tags(session, who, [user])
    return {
        "id": int(user.id), "name": customer_name(user), "tags": [mark.as_item() for mark in tags.get(int(user.id), [])],
        "state": _state(profile), "customers": figures.customers, "sales": figures.sales, "wallet": int(user.wallet_balance or 0),
        "plan": plan, "is_payg": is_payg(profile) if profile else False, "has_package": package is not None, "gigabytes": share.gb, "users": share.users,
        "ends_at": _iso(package.expires_at) if package else None, "bot": (profile.bot_username or "") if profile else "",
        "pg_username": username,
    }


async def reseller_usage(session: AsyncSession, who: MiniStaff, reseller_id: int) -> dict[str, Any]:
    """The usage report of one representative that pays by use, for the platform's admin."""
    _require_admin(who)
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(reseller_id)))
    if profile is None or not is_payg(profile):
        raise NotInShop(NOT_PAYG)
    return mini_usage(await usage_report(session, profile, get_pg()))


async def _payg_shop_of_owner(session: AsyncSession, who: MiniStaff, reseller_id: int) -> ResellerProfile:
    """The usage-billed shop for a change only the platform's owner makes; the admin role alone is not enough."""
    _require_admin(who)
    if not is_owner_principal(await resolve_bot_org_principal(session, db_user=who.user)):
        raise StaffDenied(NO_PERMISSION)
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(reseller_id)))
    if profile is None or not is_payg(profile):
        raise NotInShop(NOT_PAYG)
    return profile


async def forgive_reseller_usage(session: AsyncSession, who: MiniStaff, reseller_id: int, *, start: int, end: int) -> None:
    profile = await _payg_shop_of_owner(session, who, reseller_id)
    await forgive_usage(session, profile, get_pg(), start=start, end=end, actor=f"tg:{who.user.telegram_id}")


async def remove_reseller_cap(session: AsyncSession, who: MiniStaff, reseller_id: int) -> bool:
    return await clear_cap(session, await _payg_shop_of_owner(session, who, reseller_id), by_owner=True)


def _child_item(card: ChildCard) -> dict[str, Any]:
    kind, words = card.status
    return {
        "id": card.shop_id, "name": card.name, "username": card.username, "gigabytes": card.share.gb, "users": card.share.users,
        "sold": card.sold_gb, "is_payg": card.is_payg, "state": "" if kind == "ok" else words,
        "tone": {"rejected": "danger", "warn": "warn", "pending": "warn"}.get(kind, ""), "refusal": card.refusal or "",
        "ends_at": _iso(card.ends_at),
    }


async def children_page(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    """The sub-representatives of the signed-in representative, newest first."""
    if who.shop_id is None:
        raise StaffDenied(NO_PERMISSION)
    try:
        return {"items": [_child_item(card) for card in await list_children(session, await desk_staff(session, who))]}
    except PrincipalLifecycleError as exc:
        raise StaffDenied(exc.message) from None
