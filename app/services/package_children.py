"""What a representative's package says about sub-representatives: may they be created, and how many.

The package is the only place this is set, so a change here reaches every representative of the package at once.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerPlan, ResellerProfile
from app.services.numbers import parse_bounded_int
from app.services.payg_pricing import BASIS_TRAFFIC, PaygPriceError, rates_from_plan

# Zero sub-representatives in ``ResellerPlan.max_children`` means any number.
ANY_NUMBER = 0
MAX_CHILDREN_LIMIT = 10_000
BAD_LIMIT = "حداکثر زیرمجموعه باید عددی بین ۰ تا ۱۰٬۰۰۰ باشد؛ ۰ یعنی نامحدود"


def package_fits_children(plan: ResellerPlan | None) -> bool:
    """A PAYG package needs a price per gigabyte and no price per user; every other one can be split."""
    if plan is None or str(plan.billing_mode or "").strip().lower() != "payg":
        return True
    try:
        rates = rates_from_plan(plan)
    except PaygPriceError:
        return False
    return rates.basis == BASIS_TRAFFIC and rates.price_per_gb > 0


def package_lets_children(plan: ResellerPlan | None) -> bool:
    return getattr(plan, "can_create_children", False) is True and package_fits_children(plan)


def package_children_limit(plan: ResellerPlan | None) -> int:
    """The most sub-representatives this package allows; ``ANY_NUMBER`` without a limit."""
    return max(0, int(plan.max_children or 0)) if plan is not None and package_lets_children(plan) else ANY_NUMBER


def parse_children_limit(raw: object) -> int:
    """A typed limit; empty means any number. Raises ``ValueError`` (safe to show)."""
    text = str(raw or "").strip()
    if not text:
        return ANY_NUMBER
    try:
        return parse_bounded_int(text, 0, MAX_CHILDREN_LIMIT)
    except ValueError:
        raise ValueError(BAD_LIMIT) from None


async def set_package_children(session: AsyncSession, plan: ResellerPlan, *, allowed: bool) -> None:
    """Set the package's switch; does not commit.

    Turning it off is the owner's decision for everyone on the package, so it also ends the right somebody
    on it still had from before packages alone decided (``ResellerProfile.can_create_children``).
    """
    was_allowed, plan.can_create_children = plan.can_create_children is True, bool(allowed)
    if was_allowed and not allowed and plan.id is not None:
        await session.execute(
            update(ResellerProfile).where(ResellerProfile.plan_id == int(plan.id)).values(can_create_children=False)
        )


async def set_package_children_from_form(session: AsyncSession, plan: ResellerPlan, form: Mapping[str, Any]) -> None:
    """The owner's plan form; one that did not show the switch leaves both values as they are."""
    if not form.get("children_right_shown"):
        return
    plan.max_children = parse_children_limit(form.get("max_children"))
    await set_package_children(session, plan, allowed=bool(form.get("can_create_children")))
