"""«فروشگاه» of the Mini App and the switches of its «تنظیمات»: what the shop sells and its on/off settings.

The switches are the command center's own (``quick_switches``), written through the same service, so a timer that would
put one back is cancelled and the change is in the staff log.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import ColumnElement, ScalarSelect, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import CatalogDiscount, ChargeCode, ChildPackage, Plan
from app.services.custom_plans import exclude_custom_order_plans
from app.services.gift_codes import GIFT_CODES_PERMISSION
from app.services.miniapp_shortcuts import shortcut_viewer
from app.services.miniapp_staff import NO_PERMISSION, MiniStaff, StaffDenied
from app.services.miniapp_staff_actor import desk_staff
from app.services.quick_switches import PAYMENT_METHOD_KEYS, QuickSwitch, needs_confirmation, switches_for
from app.services.representative_rights import staff_may_manage_children
from app.services.staff_audit import actor_from_staff
from app.services.switch_schedule import set_switch_by_hand
from app.services.users import get_all_settings, on

PLANS_PERMISSION = "plans"
DISCOUNTS_PERMISSION = "catalog_discounts"
BROADCAST_PERMISSION = "broadcast"
SETTINGS_PERMISSION = "shop_settings"
CARD_AUTO_KEY = "pay_card_auto_enabled"
_PAYMENT_KEYS = frozenset((*PAYMENT_METHOD_KEYS, CARD_AUTO_KEY))


def _of_shop(owner: Any, shop_id: int | None) -> ColumnElement[bool]:
    return owner.is_(None) if shop_id is None else owner == int(shop_id)


def running_discount(now: datetime) -> ColumnElement[bool]:
    return CatalogDiscount.is_active.is_(True) & or_(CatalogDiscount.ends_at.is_(None), CatalogDiscount.ends_at > now)


def _counts(who: MiniStaff) -> dict[str, ScalarSelect[int]]:
    """Section to how many of it are on, counted as in the panel, for the sections this person may open."""
    shop_id = who.shop_id
    plans = exclude_custom_order_plans(select(func.count(Plan.id)).where(
        _of_shop(Plan.owner_reseller_id, shop_id), Plan.is_active.is_(True), Plan.is_trial.is_(False)
    ))
    discounts = select(func.count(CatalogDiscount.id)).where(
        _of_shop(CatalogDiscount.reseller_id, shop_id), running_discount(datetime.now(timezone.utc))
    )
    codes = select(func.count(ChargeCode.id)).where(
        _of_shop(ChargeCode.reseller_id, shop_id), ChargeCode.is_active.is_(True),
        or_(ChargeCode.expires_at.is_(None), ChargeCode.expires_at > func.now()),
    )
    offered = (("plans", PLANS_PERMISSION, plans), ("discounts", DISCOUNTS_PERMISSION, discounts),
               ("gifts", GIFT_CODES_PERMISSION, codes))
    return {key: query.scalar_subquery() for key, permission, query in offered if who.can(permission)}


def switches_of(who: MiniStaff) -> tuple[QuickSwitch, ...]:
    """The on/off settings this person may change here."""
    if not who.can(SETTINGS_PERMISSION):
        return ()
    return tuple(s for s in switches_for(who.shop_id) if s.permission is None or who.can(s.permission))


def _switch_item(switch: QuickSwitch, values: dict[str, str]) -> dict[str, Any]:
    is_on = on(values.get(switch.key))
    return {
        # The bot's label starts with an emoji, which the Mini App never shows.
        "code": switch.code, "label": switch.label.split(" ", 1)[-1], "on": is_on,
        "group": "payment" if switch.key in _PAYMENT_KEYS else "shop",
        "ask": needs_confirmation(switch, not is_on, values) or "",
    }


async def store_page(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    """What this person may open in the shop, how many are on in each, and the switches with what turning one asks."""
    counts = _counts(who)
    if who.shop_id is not None and staff_may_manage_children(await shortcut_viewer(session, who)):
        counts["child_plans"] = select(func.count(ChildPackage.id)).where(
            ChildPackage.owner_shop_id == who.shop_id, ChildPackage.is_active.is_(True)
        ).scalar_subquery()
    numbers = (await session.execute(select(*counts.values()))).one() if counts else ()
    switches = switches_of(who)
    values = await get_all_settings(session, reseller_id=who.shop_id) if switches else {}
    return {
        "counts": {key: int(number or 0) for key, number in zip(counts, numbers, strict=True)},
        "broadcast": who.can(BROADCAST_PERMISSION), "nodes": who.is_admin,
        "switches": [_switch_item(switch, values) for switch in switches],
    }


async def turn_switch(session: AsyncSession, who: MiniStaff, code: str, *, enabled: bool) -> bool:
    """Set one switch to the asked value; False when it already had it."""
    switch = next((s for s in switches_of(who) if s.code == code), None)
    if switch is None:
        raise StaffDenied(NO_PERMISSION)
    actor = actor_from_staff(await desk_staff(session, who), shop_id=who.shop_id)
    return await set_switch_by_hand(session, switch=switch, shop_id=who.shop_id, enabled=enabled, actor=actor)
