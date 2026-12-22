"""The PasarGuard options a web plan form saves beside period and volume, read and checked together.

Each option keeps its own rules in its module (``plan_hwid``, ``plan_start``); this one reads them
from the form in one step, checks them against the staff's PasarGuard role before anything is
written, and applies them to the plan, so every plan form (sales, trial, edit) saves the same set.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.services.device_limit import DeviceLimit
from app.services.plan_hwid import plan_device_limit, resolve_plan_device_limit, set_plan_device_limit
from app.services.plan_start import PlanStart, plan_start, resolve_plan_start, set_plan_start


@dataclass(frozen=True, slots=True)
class PlanFormOptions:
    device_limit: DeviceLimit
    start: PlanStart


async def resolve_plan_form_options(
    staff: dict | None,
    form: Mapping[str, Any],
    *,
    plan: Any | None,
    template_id: int | None,
    duration_days: int,
    label: str,
    session: Any,
) -> PlanFormOptions:
    """The options to save on ``plan`` (``None`` for a new plan); ``ValueError`` carries a safe message.

    A field missing from the form keeps the plan's value (a new plan's default).
    """
    device_limit = await resolve_plan_device_limit(
        staff, form, current=plan_device_limit(plan), template_id=template_id, label=label, session=session
    )
    start = await resolve_plan_start(
        staff, form, current=plan_start(plan), template_id=template_id, duration_days=duration_days,
        label=label, session=session,
    )
    return PlanFormOptions(device_limit=device_limit, start=start)


def apply_plan_form_options(plan: Any, options: PlanFormOptions) -> None:
    set_plan_device_limit(plan, options.device_limit)
    set_plan_start(plan, options.start)
