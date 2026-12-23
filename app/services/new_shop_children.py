"""Whether a new representative may create sub-representatives: its package's switch, or the owner's own choice.

Decided once, when the shop is made. Later the owner changes it on the representative itself
(``representative_rights``), so editing a package never changes the representatives it already made.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.db.models import ResellerPlan
from app.services.payg_pricing import BASIS_TRAFFIC, PaygPriceError, rates_from_plan
from app.services.platform_identity import is_explicit_owner_staff

# The field of the forms that make a representative; an empty value follows the package.
CHOICE_FIELD = "children_right"
_CHOICES = {"on": True, "off": False}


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


def new_shop_may_create_children(plan: ResellerPlan | None, chosen: bool | None) -> bool:
    if chosen is None:
        return package_lets_children(plan)
    return chosen and package_fits_children(plan)


def choice_from_form(form: Mapping[str, Any], staff: Mapping[str, Any] | None) -> bool | None:
    """The owner's choice for this one representative; None follows the package, also for everyone else."""
    if not is_explicit_owner_staff(dict(staff or {})):
        return None
    return _CHOICES.get(str(form.get(CHOICE_FIELD) or "").strip())
