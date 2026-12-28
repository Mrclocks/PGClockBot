"""A representative's own sub-representatives in the Mini App: the list, one card with what can be given, the changes.

Every rule and the scope check live in ``representative_desk``; here is only who calls and the answer for the screen.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable, Collection, Iterable
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ChildPackage
from app.services import representative_desk as desk
from app.services.child_application_desk import own_waiting_count
from app.services.child_packages import active_packages
from app.services.gift_codes import utc
from app.services.miniapp_customers import NotInShop
from app.services.miniapp_staff import NO_PERMISSION, MiniStaff, StaffDenied
from app.services.miniapp_staff_actor import desk_staff
from app.services.prepaid_shares import PrepaidOffer
from app.services.principal_child_provisioning import (
    ChildProvisionError,
    Level2ProvisionRequest,
    provision_level2_child,
)
from app.services.principal_l2_lifecycle import PrincipalLifecycleError
from app.services.representative_groups import GroupAccess
from app.services.representative_login import LINK_MINUTES, login_card, telegram_url
from app.services.representative_permissions import PermissionAccess
from app.services.representative_rights import attach_family_rights
from app.services.representative_share_changes import Room
from app.services.representative_shares import ShareError

logger = logging.getLogger(__name__)

PAGE_SIZE = 30
NOT_FOUND_CODES = frozenset({"not_found", "out_of_scope", "not_level2", "cannot_manage_owner", "cannot_manage_self", "invalid_id"})
TONES = {"rejected": "danger", "warn": "warn", "pending": "warn"}
APPLYING = "ذخیره شد؛ پاسارگارد هنوز تأیید نکرده و خودکار تکرار می‌شود"
PENDING = "پاسخ پاسارگارد نرسید؛ ساخت خودکار کامل می‌شود و تا آن زمان ورود کار نمی‌کند"
ALREADY_MADE = "این زیرمجموعه قبلاً ساخته شده است؛ برای دیدن رمز، «رمز تازه» بسازید"


@asynccontextmanager
async def _refusals() -> AsyncIterator[None]:
    try:
        yield
    except PrincipalLifecycleError as exc:
        if exc.code in NOT_FOUND_CODES:
            raise NotInShop(exc.message) from None
        raise StaffDenied(exc.message) from None
    except ChildProvisionError as exc:
        raise ValueError(exc.message) from exc


async def representative_staff(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    if who.shop_id is None:
        raise StaffDenied(NO_PERMISSION)
    return await attach_family_rights(session, await desk_staff(session, who))


def _item(card: desk.ChildCard) -> dict[str, Any]:
    kind, words = card.status
    return {
        "id": card.principal_id, "name": card.name, "username": card.username, "gigabytes": card.share.gb,
        "users": card.share.users, "sold": card.sold_gb, "is_payg": card.is_payg, "state": "" if kind == "ok" else words,
        "tone": TONES.get(kind, ""), "refusal": card.refusal or "",
        "fixed": card.fixed_gb, "period": card.period_gb, "plan": card.package_name,
        "ends_at": utc(card.ends_at).isoformat() if card.ends_at else None,
    }


async def children_page(session: AsyncSession, who: MiniStaff, *, page: int = 1) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        found = await desk.children_page(session, staff, page=page, size=PAGE_SIZE)
    creation = await desk.own_creation_state(session, staff)
    return {
        "items": [_item(card) for card in found.cards], "total": found.pager["total"], "page": found.pager["page"],
        "has_more": found.pager["has_next"], "closed": creation.refusal or "", "limit": creation.limit, "made": creation.made,
        "waiting": await own_waiting_count(session, staff),
    }


def _room(room: Room) -> dict[str, Any]:
    return {"gb": room.gb, "users": room.users}


def _plans(plans: Iterable[ChildPackage], price_of: Callable[[ChildPackage], int] | None) -> list[dict[str, Any]]:
    """The packages to choose from; ``amount`` is what giving one costs a PAYG representative now."""
    return [
        {"id": plan.id, "label": plan.name, "gigabytes": int(plan.gb), "days": int(plan.duration_days),
         "amount": price_of(plan) if price_of else None}
        for plan in plans
    ]


def _offer(offer: PrepaidOffer | None) -> dict[str, int] | None:
    if offer is None:
        return None
    return {"price": offer.price_per_gb, "spendable": max(0, offer.spendable), "paid": offer.paid_gb}


def group_items(access: GroupAccess) -> list[dict[str, Any]]:
    if not access.is_choosable:
        return []
    return [{"id": choice.id, "label": choice.name, "on": choice.chosen} for choice in access.choices]


def permission_items(access: PermissionAccess) -> list[dict[str, Any]]:
    return [
        {"title": group.title, "items": [
            {"id": perm.key, "label": perm.label, "on": perm.key in access.chosen} for perm in group.perms
        ]}
        for group in access.groups
    ]


async def or_note(work: Any, notes: list[str]) -> Any:
    """What the panel says now, or why it is not known; the window works without it, saving checks it again."""
    try:
        return await work
    except ShareError as exc:
        logger.info("part of a sub-representative's window is unknown", exc_info=True)
        if str(exc) not in notes:
            notes.append(str(exc))
        return None


async def child_card(session: AsyncSession, who: MiniStaff, principal_id: int) -> dict[str, Any]:
    staff, notes = await representative_staff(session, who), []
    async with _refusals():
        family = await desk.managed_family(session, staff, principal_id)
        card = await desk.child_card(session, family)
        permissions = await desk.permissions_of(session, family)
        room = await or_note(desk.room_for(session, family.parent_shop_id, except_child=family.child_admin), notes)
        offer = await or_note(desk.offer_for(session, staff, family), notes)
        groups = await or_note(desk.groups_of(session, family), notes)
        plans = await desk.packages_for(session, family, card.package_id)
    return {
        **_item(card), "is_on": card.is_on, "in_family": card.in_family, "has_telegram": card.has_telegram,
        "unsold": card.unsold_gb, "days": card.days_left, "earlier_note": card.earlier_note,
        "off_effect": card.turn_off_effect, "remove_effect": desk.REMOVE_EFFECT, "note": notes[0] if notes else "",
        "room": _room(room) if room else None, "offer": _offer(offer), "groups": group_items(groups) if groups else [],
        "permissions": permission_items(permissions), "has_period": card.in_family and not card.is_prepaid,
        "generation": card.generation, "renew_effect": desk.RENEW_EFFECT,
        "plans": _plans(plans, (lambda plan: desk.renewal_price(offer, card, plan)) if offer else None),
    }


async def new_child(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    """What a new sub-representative can get now."""
    staff, notes = await representative_staff(session, who), []
    refusal = (await desk.own_creation_state(session, staff)).refusal
    if refusal:
        raise StaffDenied(refusal)
    async with _refusals():
        room = await or_note(desk.own_room(session, staff), notes)
        offer = await desk.offer_for_new(session, staff)
        groups = await or_note(desk.groups_for_new(session, staff), notes)
    plans = await active_packages(session, staff)
    return {
        "plans": _plans(plans, (lambda plan: offer.amount_for(int(plan.gb))) if offer else None),
        "room": _room(room) if room else None, "offer": _offer(offer), "groups": group_items(groups) if groups else [],
        "note": notes[0] if notes else "",
    }


async def _login_answer(
    session: AsyncSession, staff: dict[str, Any], principal_id: int, login: tuple[str, str], *, note: str = ""
) -> dict[str, Any]:
    card = await login_card(session, staff, principal_id, login)
    return {"changed": True, "login": {
        "username": card.username, "password": card.password, "web_url": card.web_url, "pg_url": card.pg_url,
        "telegram_url": card.telegram_url, "minutes": LINK_MINUTES, "note": note,
    }}


async def create_child(
    session: AsyncSession, who: MiniStaff, *, username: str, gb: int, users: int, groups: Collection[int],
    expected_amount: int | None, request_key: str, package_id: int | None = None,
) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        made = await provision_level2_child(session, staff, Level2ProvisionRequest(
            pg_username=username, idempotency_key=request_key, gb=gb, users=users, group_ids=tuple(groups),
            expected_amount=expected_amount, package_id=package_id,
        ))
        if not made.created:
            return {"changed": True, "message": ALREADY_MADE}
        return await _login_answer(
            session, staff, int(made.principal.id), (made.pg_username, made.password), note=PENDING if made.pending else "",
        )


async def change_share(
    session: AsyncSession, who: MiniStaff, principal_id: int, *, gb: int, users: int, expected_amount: int | None,
    period_gb: int | None = None,
) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        done = await desk.change_share(
            session, staff, principal_id, gb=gb, users=users, expected_amount=expected_amount, period_gb=period_gb,
        )
    return {"changed": True, **({} if done.applied else {"message": APPLYING})}


async def renew(
    session: AsyncSession, who: MiniStaff, principal_id: int, *, package_id: int, generation: int, expected_amount: int | None
) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        done = await desk.renew(
            session, staff, principal_id, package_id=package_id, generation=generation, expected_amount=expected_amount,
        )
    return {"changed": True, **({} if done.applied else {"message": APPLYING})}


async def take_back(session: AsyncSession, who: MiniStaff, principal_id: int) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        done = await desk.take_back(session, staff, principal_id)
    return {"changed": True, **({} if done.applied else {"message": APPLYING})}


async def change_end(session: AsyncSession, who: MiniStaff, principal_id: int, days: int | None) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        await desk.change_end(session, staff, principal_id, days)
    return {"changed": True}


async def change_groups(session: AsyncSession, who: MiniStaff, principal_id: int, groups: Collection[int]) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        await desk.change_groups(session, staff, principal_id, groups)
    return {"changed": True}


async def change_permissions(session: AsyncSession, who: MiniStaff, principal_id: int, keys: Collection[str]) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        await desk.change_permissions(session, staff, principal_id, keys)
    return {"changed": True}


async def new_login(session: AsyncSession, who: MiniStaff, principal_id: int) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        login = await desk.new_login(session, staff, principal_id)
        return await _login_answer(session, staff, principal_id, login)


async def owner_link(session: AsyncSession, who: MiniStaff, principal_id: int) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        return {"changed": True, "telegram_url": await telegram_url(session, staff, principal_id), "minutes": LINK_MINUTES}


async def switch(session: AsyncSession, who: MiniStaff, principal_id: int, *, on: bool) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        later = await desk.switch_child(session, staff, principal_id, on=on)
    return {"changed": True, **({"message": later} if later else {})}


async def remove(session: AsyncSession, who: MiniStaff, principal_id: int, *, reason: str) -> dict[str, Any]:
    staff = await representative_staff(session, who)
    async with _refusals():
        moved = await desk.remove_child(session, staff, principal_id, reason=reason, actor=str(staff.get("username") or ""))
    return {"changed": True, "message": "زیرمجموعه حذف شد" + (f"؛ {moved}" if moved else "")}
