"""The shop's plans in the Mini App: the list, their basic numbers, on and off, and a copy to make a new one from.

What a plan delivers (its panel groups or template) is chosen in the web panel; a copy keeps it, so a new plan with
another price, period or volume needs only a phone.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan, PlanCategory
from app.services.miniapp_customers import NotInShop
from app.services.miniapp_staff import MiniStaff
from app.services.miniapp_staff_actor import desk_staff, panel_staff
from app.services.miniapp_store import PLANS_PERMISSION
from app.services.plan_basic_fields import set_basic_field
from app.services.plan_clone import clone_plan
from app.services.plans_catalog import get_owned_plan, list_catalog_plans
from app.services.staff_action_claims import ClaimedAction, run_once
from app.services.staff_audit import actor_from_staff, add_staff_action

PLAN_NOT_FOUND = "پلن پیدا نشد"
TRIAL_STAYS = "پلن تست از پنل وب مدیریت می‌شود"
# Changing one of these is checked against what the shop's PasarGuard role may grant.
SIZE_FIELDS = frozenset({"days", "gb"})
FIELD_WORDS = {"name": "نام", "price": "قیمت", "days": "مدت", "gb": "حجم", "sort": "ترتیب"}


def _item(plan: Plan, categories: Mapping[int, str]) -> dict[str, Any]:
    return {
        "id": int(plan.id), "name": plan.name, "price": int(plan.price or 0), "days": int(plan.duration_days or 0),
        "gigabytes": float(plan.data_limit_gb) if plan.data_limit_gb else None, "sort": int(plan.sort_order or 0),
        "on": bool(plan.is_active), "is_trial": bool(plan.is_trial), "category": categories.get(int(plan.category_id or 0), ""),
    }


async def _category_names(session: AsyncSession, plans: list[Plan]) -> dict[int, str]:
    ids = {int(plan.category_id) for plan in plans if plan.category_id}
    if not ids:
        return {}
    found = await session.execute(select(PlanCategory.id, PlanCategory.name).where(PlanCategory.id.in_(ids)))
    return {int(row.id): row.name for row in found}


async def plans_page(session: AsyncSession, who: MiniStaff) -> dict[str, Any]:
    """Every plan of the shop in the order customers see them."""
    who.require(PLANS_PERMISSION)
    plans = await list_catalog_plans(session, await desk_staff(session, who))
    categories = await _category_names(session, plans)
    return {"items": [_item(plan, categories) for plan in plans]}


async def _own_plan(session: AsyncSession, staff: dict, plan_id: int) -> Plan:
    plan = await get_owned_plan(session, int(plan_id), staff)
    if plan is None:
        raise NotInShop(PLAN_NOT_FOUND)
    return plan


async def edit_plan(session: AsyncSession, who: MiniStaff, plan_id: int, fields: Mapping[str, str]) -> bool:
    """Set the given basic fields from their typed text, all or none; False when nothing was given."""
    who.require(PLANS_PERMISSION)
    changes = {code: text for code, text in fields.items() if code in FIELD_WORDS}
    if not changes:
        return False
    staff = await (panel_staff if SIZE_FIELDS & changes.keys() else desk_staff)(session, who)
    plan = await _own_plan(session, staff, plan_id)
    for code, text in changes.items():
        await set_basic_field(session, plan, code, text, staff=staff)
    add_staff_action(
        session, actor_from_staff(staff, shop_id=who.shop_id), action="plan_edit", target_type="plan",
        target_id=int(plan.id), reason="، ".join(FIELD_WORDS[code] for code in changes),
    )
    await session.commit()
    return True


async def switch_plan(session: AsyncSession, who: MiniStaff, plan_id: int, *, on: bool) -> bool:
    """Offer the plan to customers, or hide it; services already bought with it stay. False when it already was so."""
    who.require(PLANS_PERMISSION)
    staff = await desk_staff(session, who)
    plan = await _own_plan(session, staff, plan_id)
    if plan.is_trial:
        # The platform's trial plan follows its own switch; turning only the plan would leave the two apart.
        raise ValueError(TRIAL_STAYS)
    if bool(plan.is_active) == on:
        return False
    plan.is_active = on
    add_staff_action(
        session, actor_from_staff(staff, shop_id=who.shop_id), action="plan_on" if on else "plan_off", target_type="plan",
        target_id=int(plan.id), reason=plan.name,
    )
    await session.commit()
    return True


async def copy_plan(session: AsyncSession, who: MiniStaff, plan_id: int, *, request_key: str) -> bool:
    """Make a copy that is off until it is turned on; False when this window already made it."""
    who.require(PLANS_PERMISSION)
    staff = await desk_staff(session, who)
    plan = await _own_plan(session, staff, plan_id)
    if plan.is_trial:
        raise ValueError(TRIAL_STAYS)

    async def clone() -> int:
        return int((await clone_plan(session, int(plan_id), owner_reseller_id=who.shop_id)).id)

    return await run_once(
        session, actor_from_staff(staff, shop_id=who.shop_id), ClaimedAction("plan_copy", "plan", None, plan.name),
        request_key=request_key, work=clone,
    )
