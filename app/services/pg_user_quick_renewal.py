"""«تمدید»: a new period for a subscription in one step, for a number of days or as one of the shop's plans.

The period starts now with the usage back at zero, as every renewal by staff does; the days that are left are added
unless staff turn that off. The window's request key makes the renewal happen once, however often it is sent.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan
from app.services.customer_action_notices import notify_customers, pg_user_targets
from app.services.date_display import format_date
from app.services.numbers import to_fa_digits
from app.services.payg_gate import charged_note
from app.services.pg_access import staff_user_actions
from app.services.pg_action_errors import panel_error_text
from app.services.pg_quota import PgQuotaError
from app.services.pg_user_edit import (
    BYTES_PER_GB,
    SECONDS_PER_DAY,
    QuotaEdit,
    duration_days,
    end_timestamp,
    renewal_refusal,
)
from app.services.pg_user_renewal import reset_after_edit
from app.services.pg_user_write import PgUserSaved, save_quota
from app.services.plans_catalog import get_owned_plan, list_catalog_plans
from app.services.provision_gate import ProvisionError
from app.services.shop_scope import resolve_shop_scope_id
from app.services.staff_action_claims import ClaimedAction, run_once
from app.services.staff_audit import actor_from_staff

# The name in the staff log and of the customer's message.
ACTION = "service_renew"
DAY_CHOICES = (30, 60, 90)
PLANS_SHOWN = 100
BY_PLAN = "plan"

PICK_PLAN = "پلن را انتخاب کنید"
PICK_DAYS = "مدت را حداقل ۱ روز بنویسید"
HAS_CHANGED = "زمان این اشتراک در این فاصله عوض شده است. پنجره را دوباره باز کنید."


@dataclass(frozen=True, slots=True)
class QuickRenewal:
    """What was done, in words for staff; ``error`` says why the usage was not reset."""

    message: str
    error: str = ""


def seen_end(user: Mapping[str, Any]) -> str:
    """The end date the window was opened on; a renewal of any other date is refused."""
    return str(end_timestamp(user))


def _is_offered(plan: Plan) -> bool:
    """A template plan is left out: its volume and days are known only to the template."""
    return bool(plan.is_active and not plan.is_trial and not plan.pg_template_id)


async def renewal_plans(session: AsyncSession, staff: dict) -> list[Plan]:
    plans = await list_catalog_plans(session, staff, include_trial=False)
    return [plan for plan in plans if _is_offered(plan)][:PLANS_SHOWN]


async def _new_period(session: AsyncSession, staff: dict, form: Mapping[str, Any]) -> tuple[int, int | None]:
    """The chosen days (0: no end) and volume in bytes (0: unlimited, None: as it is)."""
    if form.get("by") != BY_PLAN:
        days = duration_days(str(form.get("days") or ""))
        if not days:
            raise ValueError(PICK_DAYS)
        return days, None
    text = str(form.get("plan_id") or "").strip()
    plan = await get_owned_plan(session, int(text), staff) if text.isascii() and text.isdecimal() and len(text) < 10 else None
    if plan is None or not _is_offered(plan):
        raise ValueError(PICK_PLAN)
    return int(plan.duration_days or 0), int(float(plan.data_limit_gb or 0) * BYTES_PER_GB)


def _new_quota(
    current: Mapping[str, Any], days: int, volume: int | None, *, keeps_days_left: bool, now_ts: int
) -> QuotaEdit:
    start = max(now_ts, end_timestamp(current)) if keeps_days_left else now_ts
    is_new_volume = volume is not None and volume != int(current.get("data_limit") or 0)
    return QuotaEdit(data_limit=volume if is_new_volume else None, expire_ts=start + days * SECONDS_PER_DAY if days else 0)


def _message(saved: PgUserSaved, quota: QuotaEdit, charges: list[Any]) -> str:
    end = to_fa_digits(format_date(datetime.fromtimestamp(quota.expire_ts, timezone.utc))) if quota.expire_ts else "بدون پایان"
    until = f"تا {end} تمدید شد" if quota.expire_ts else f"تمدید شد ({end})"
    return f"{saved.username} {until}{charged_note([*saved.charges, *charges])}"


async def renew_quickly(
    session: AsyncSession, client: Any, staff: dict, current: Mapping[str, Any], form: Mapping[str, Any]
) -> QuickRenewal | None:
    """Renew ``current``, a user the caller checked to be within reach; None when this window already did.

    A refusal is a ``ValueError`` in safe words, ``UnknownOutcome`` means that the panel never answered.
    """
    if refusal := renewal_refusal(current):
        raise ValueError(refusal)
    now_ts, user_id = int(time.time()), int(current["id"])
    days, volume = await _new_period(session, staff, form)
    quota = _new_quota(current, days, volume, keeps_days_left=form.get("keep_days") == "1", now_ts=now_ts)
    targets = await pg_user_targets(session, staff, pg_user_id=user_id) if form.get("notify") == "1" else []
    done: list[QuickRenewal] = []

    async def renew() -> None:
        # Checked after the claim: a second click finds its key used, not a date that its first click has moved.
        if str(form.get("seen_end") or "") != seen_end(current):
            raise ValueError(HAS_CHANGED)
        try:
            saved = await save_quota(session, client, staff, current, quota, now_ts=now_ts)
        except (ProvisionError, PgQuotaError) as exc:
            raise ValueError(panel_error_text(exc)) from None
        charges, error = [], ""
        if staff_user_actions(staff)["reset_usage"]:
            charges, error = await reset_after_edit(
                session, client, staff, user_id, limit_before=int(current.get("data_limit") or 0)
            )
        done.append(QuickRenewal(_message(saved, quota, charges), error))

    is_first = await run_once(
        session, actor_from_staff(staff, shop_id=resolve_shop_scope_id(staff)), ClaimedAction(ACTION, "pg_user", user_id),
        request_key=form.get("request_key"), work=renew,
    )
    if not is_first:
        return None
    await notify_customers(session, targets, action=ACTION, reason="")
    return done[0]
