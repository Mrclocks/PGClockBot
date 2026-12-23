"""Create the PasarGuard user a plan describes, in the shop's own ceiling and at its own price.

Shared by a plan assigned to a customer (``bot_user_admin``) and an account sold by hand (``panel_accounts``).
The order never changes: check the limits, hold the volume, take the charge, write to the panel. The caller settles:
``discard_plan_user`` undoes a user whose own follow-up failed.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Plan, ResellerCharge
from app.services import pasarguard
from app.services.db_safe import rollback_quiet
from app.services.pasarguard import (
    PasarGuardError,
    build_user_create_payload,
    parse_group_ids,
)
from app.services.payg_charges import new_request_key
from app.services.payg_gate import (
    charge_shop_change,
    read_template_volume,
    settle_failed_charge,
    shop_charges_at_creation,
)
from app.services.payg_pricing import ChargeEvent, ServiceChange
from app.services.plan_hwid import plan_hwid_value, template_followup_payload
from app.services.plan_panel_groups import assert_panel_assigned_group, plan_uses_panel_groups
from app.services.plan_start import delivery_on_hold, delivery_wait_seconds
from app.services.provision_gate import (
    ProvisionError,
    assert_provision_create,
    hold_plan_create,
    new_hold_key,
    settle_failed_hold,
)
from app.services.redact import user_safe_error
from app.services.volume_allocation import HOLD_TTL, HeldVolume, release_volume_hold

logger = logging.getLogger(__name__)

GB = 1024**3
SECONDS_PER_DAY = 86400
NO_GROUPS = "هیچ گروهی برای ساخت کاربر انتخاب نشده — در وب‌پنل برای پلن، گروه پاسارگارد را انتخاب کنید"
OWNER_NOT_SET = "کاربر ساخته شد ولی مالکیت قابل تنظیم نیست — اختصاص لغو شد"
NO_ID_RETURNED = "ساخت کاربر پاسارگارد شناسه برنگرداند — اختصاص لغو شد"
CREATE_FAILED = "ساخت کاربر در پاسارگارد ناموفق بود"
ASSIGN_FAILED = "اختصاص پلن ناموفق بود"


class PlanUserRefused(ValueError):
    """Refused before anything was sent to the panel; the message is safe to show."""


@dataclass(frozen=True, slots=True)
class PlanUserOrder:
    """One user to create: ``shop_id`` is the acting shop (None = platform), whose panel admin will own the user."""

    plan: Plan
    shop_id: int | None
    staff: dict | None
    username: str
    note: str
    # The same key never charges twice, so a try after a lost answer reuses the first charge.
    charge_key: str = ""
    # A user without a local service row is counted by its hold until the panel sync sees it.
    hold_ttl: timedelta = HOLD_TTL


@dataclass(frozen=True, slots=True)
class PlanLimits:
    data_limit: int | None
    expire_ts: int | None
    hwid_limit: int | None


@dataclass(slots=True)
class CreatedPlanUser:
    """The user as the panel answered, with the hold and charge the caller still has to settle."""

    client: Any
    limits: PlanLimits
    hold: HeldVolume | None = None
    charge: ResellerCharge | None = None
    info: dict[str, Any] | None = None
    user_id: int | None = None


async def shop_panel_client(session: AsyncSession, shop_id: int | None) -> Any:
    """The shop's own panel admin; the bot's admin only for the platform."""
    return await pasarguard.get_pg_for_reseller(session, int(shop_id)) if shop_id else pasarguard.get_pg()


def plan_limits(plan: Plan, *, now_ts: int) -> PlanLimits:
    data_limit = int(float(plan.data_limit_gb) * GB) if plan.data_limit_gb is not None else None
    expire_ts = now_ts + int(plan.duration_days) * SECONDS_PER_DAY if plan.duration_days else None
    return PlanLimits(data_limit, expire_ts, plan_hwid_value(plan))


async def _assert_allowed(session: AsyncSession, order: PlanUserOrder, limits: PlanLimits, pg_owner: str | None, role_id: int | None) -> None:
    if order.staff is None and not order.shop_id:
        return
    plan = order.plan
    try:
        await assert_provision_create(
            session, staff=order.staff, reseller_user_id=order.shop_id, pg_admin_username=pg_owner, pg_role_id=role_id,
            data_limit=limits.data_limit, expire_ts=limits.expire_ts, hwid_limit=limits.hwid_limit,
            from_template=bool(plan.pg_template_id), template_id=plan.pg_template_id or None,
            on_hold_timeout=delivery_wait_seconds(plan), quantity=1,
        )
    except ProvisionError as exc:
        raise PlanUserRefused(exc.message) from exc


def _plan_groups(plan: Plan) -> list[int]:
    if plan.pg_template_id:
        return []
    groups = parse_group_ids(getattr(plan, "pg_group_ids", None))
    if not groups and not plan_uses_panel_groups(plan):
        raise PlanUserRefused(NO_GROUPS)
    return groups


async def _hold(session: AsyncSession, order: PlanUserOrder, pg: Any, limits: PlanLimits) -> HeldVolume | None:
    try:
        return await hold_plan_create(
            session, shop_id=order.shop_id, pg=pg, template_id=order.plan.pg_template_id,
            data_limit=limits.data_limit, key=new_hold_key("assign"), ttl=order.hold_ttl,
        )
    except ProvisionError as exc:
        raise PlanUserRefused(exc.message) from exc


async def _charge(
    session: AsyncSession, order: PlanUserOrder, pg: Any, limits: PlanLimits, hold: HeldVolume | None
) -> ResellerCharge | None:
    """Take the shop's PAYG charge; frees the hold when refused."""
    if not order.shop_id or not await shop_charges_at_creation(session, order.shop_id):
        return None
    plan = order.plan
    try:
        volume, days = int(limits.data_limit or 0), int(plan.duration_days or 0)
        if plan.pg_template_id:
            volume, days = await read_template_volume(pg, int(plan.pg_template_id))
        return await charge_shop_change(
            session, shop_id=order.shop_id,
            change=ServiceChange(ChargeEvent.CREATE, data_limit_bytes=volume, days=days),
            request_key=order.charge_key or f"assign:{new_request_key()}", pg_username=order.username,
            panel_target={"plan_id": int(plan.id), "username": order.username}, created_by="assign",
        )
    except ProvisionError as exc:
        await release_volume_hold(session, hold)
        await session.commit()
        raise PlanUserRefused(exc.message) from exc


async def _send(order: PlanUserOrder, created: CreatedPlanUser, groups: list[int], pg_owner: str | None) -> None:
    """Write the user to the panel, then what a template or another owner still needs."""
    plan, pg, limits = order.plan, created.client, created.limits
    if plan.pg_template_id:
        answer = await pg.create_user_from_template(
            {"username": order.username, "user_template_id": plan.pg_template_id, "note": order.note}
        )
    else:
        answer = await pg.create_user(build_user_create_payload(
            username=order.username, group_ids=groups, data_limit=limits.data_limit, expire_ts=limits.expire_ts,
            hwid_limit=limits.hwid_limit, note=order.note, on_hold=delivery_on_hold(plan, now_ts=int(time.time())),
        ))
    created.info = answer if isinstance(answer, dict) else None
    raw_id = (created.info or {}).get("id")
    created.user_id = int(raw_id) if raw_id else None
    if plan_uses_panel_groups(plan):
        assert_panel_assigned_group(created.info)
    followup = template_followup_payload(
        plan, is_custom=False, data_limit=limits.data_limit, expire_ts=limits.expire_ts
    )
    if followup and created.user_id:
        await pg.modify_user_by_id(created.user_id, followup)
    if order.shop_id and getattr(pg, "_login_username", None) is None:
        if not pg_owner or not created.user_id:
            raise ValueError(OWNER_NOT_SET)
        await pg.set_owner_by_id(created.user_id, pg_owner)
    elif order.shop_id and not created.user_id:
        raise ValueError(NO_ID_RETURNED)


async def create_plan_user(session: AsyncSession, order: PlanUserOrder) -> CreatedPlanUser:
    """Create the user. ``PlanUserRefused`` means nothing was sent; any other error came from the panel.

    On success the caller settles ``charge`` and, once a service row carries the volume, ``hold``.
    """
    # orders is above this module in the import order, so its helper is loaded on use.
    from app.services.orders import _reseller_pg_link

    pg = await shop_panel_client(session, order.shop_id)
    pg_owner, role_id = await _reseller_pg_link(session, order.shop_id)
    limits = plan_limits(order.plan, now_ts=int(time.time()))
    await _assert_allowed(session, order, limits, pg_owner, role_id)
    groups = _plan_groups(order.plan)
    hold = await _hold(session, order, pg, limits)
    created = CreatedPlanUser(pg, limits, hold, await _charge(session, order, pg, limits, hold))
    try:
        await _send(order, created, groups, (pg_owner or "").strip() or None)
    except Exception as exc:
        await discard_plan_user(session, created, exc)
        raise
    return created


async def discard_plan_user(session: AsyncSession, created: CreatedPlanUser, exc: BaseException) -> None:
    """Undo a user that could not be finished, then settle its hold and charge by what the panel said."""
    if created.user_id:
        try:
            await created.client.delete_user_by_id(created.user_id)
        except Exception:  # noqa: BLE001 - best-effort cleanup; the caller reports the first error
            logger.warning("rollback PG user failed uid=%s", created.user_id, exc_info=True)
    try:
        await session.rollback()
    except SQLAlchemyError:
        await rollback_quiet(session)
    await settle_failed_hold(session, created.hold, exc, panel_touched=True)
    await settle_failed_charge(session, created.charge, exc, panel_touched=True)


def assign_error(exc: Exception) -> ValueError:
    """The error to show staff for a failed creation; never the panel's own text."""
    if isinstance(exc, PasarGuardError):
        return ValueError(exc.user_message(fallback=CREATE_FAILED))
    if isinstance(exc, ValueError):
        return exc
    return ValueError(user_safe_error(exc, fallback=ASSIGN_FAILED, limit=400))
