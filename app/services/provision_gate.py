"""Shared Provision Gate: PG quota + Billing empty-balance policy + volume holds.

Every operation that creates a new financial commitment for a reseller shop
must pass through here (create user, renew, volume/plan change, similar).
Volume rules live in ``volume_allocation``; the ``hold_*`` helpers here are the only
entry points callers use, right before their panel call.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile, UserService
from app.services.billing import BillingError, assert_billing_allows_provision
from app.services.db_safe import rollback_quiet
from app.services.panel_identity import still_on_panel
from app.services.pg_quota import (
    PgQuotaError,
    PgQuotaUnreadable,
    PgUserBoundError,
    QuotaRefusal,
    assert_can_create_user,
    assert_can_modify_user,
    assert_can_mutate_owned_users,
    assert_reseller_can_deliver,
    assert_reseller_can_renew,
)
from app.services.pg_read_cache import uncached_reads
from app.services.pg_user_scope import pg_user_owner_username
from app.services.shop_scope import shop_owner_id
from app.services.switched_off import is_switched_off
from app.services.volume_allocation import (
    CUSTOMER_UNAVAILABLE_MSG,
    HOLD_TTL,
    Audience,
    HeldVolume,
    VolumeAllocationError,
    grant_volume_hold,
    hold_volume,
    is_hard_panel_rejection,
    record_service_limit,
    release_volume_hold,
    shop_is_gated,
)

logger = logging.getLogger(__name__)

USER_UNREADABLE = "حجم و مصرف این کاربر از پاسارگارد خوانده نشد؛ چیزی تغییر نکرد. کمی بعد دوباره تلاش کنید"


class ProvisionError(Exception):
    """Unified provision failure (quota or billing).

    ``refusal`` is set when the shop's panel account refused; billing and volume limits alert their staff themselves.
    """

    def __init__(self, message: str, *, refusal: QuotaRefusal | None = None):
        self.message = message
        self.refusal = refusal
        super().__init__(message)


class ProvisionUnreadable(ProvisionError):
    """The panel did not answer, so the quota is unknown; the operation itself was not refused."""


class ProvisionBoundError(ProvisionError):
    """The chosen volume or period is outside the role's bounds for one user; a buyer may read it."""


class ShopCannotDeliver(ValueError):
    """The shop's own panel account refuses the delivery; the message is for its staff, not the buyer."""


def _wrap(exc: Exception) -> ProvisionError:
    if isinstance(exc, PgQuotaUnreadable):
        return ProvisionUnreadable(exc.message)
    if isinstance(exc, PgUserBoundError):
        return ProvisionBoundError(exc.message, refusal=exc.refusal)
    if isinstance(exc, VolumeAllocationError):
        return ProvisionError(exc.user_message())
    if isinstance(exc, (PgQuotaError, BillingError, ProvisionError)):
        return ProvisionError(getattr(exc, "message", str(exc)), refusal=getattr(exc, "refusal", None))
    return ProvisionError(str(exc))


def reseller_id_from_staff(staff: dict | None) -> int | None:
    """Billing applies to reseller shop owners (not platform admin / bare pg_staff)."""
    return shop_owner_id(staff)


async def assert_provision_create(
    session: AsyncSession,
    *,
    staff: dict | None = None,
    reseller_user_id: int | None = None,
    pg_admin_username: str | None = None,
    pg_role_id: int | None = None,
    data_limit: int | None = None,
    expire_ts: int | None = None,
    hwid_limit: int | None = None,
    from_template: bool = False,
    template_id: int | None = None,
    on_hold_timeout: int | None = None,
    quantity: int = 1,
) -> None:
    """Gate for creating users (shop delivery or PG panel create).

    With ``template_id`` the template's device limit (or ``hwid_limit``, written after a
    template create) is checked against the role, which PasarGuard skips for templates.
    ``on_hold_timeout`` is the longest wait (seconds) an on-hold create sends.
    """
    rid = reseller_user_id
    if rid is None and staff is not None:
        rid = reseller_id_from_staff(staff)

    try:
        await assert_billing_allows_provision(session, reseller_user_id=rid)
    except BillingError as e:
        raise _wrap(e) from e

    try:
        if staff is not None and pg_admin_username is None:
            await assert_can_create_user(
                staff,
                data_limit=data_limit,
                expire_ts=expire_ts,
                hwid_limit=hwid_limit,
                from_template=from_template,
                template_id=template_id,
                on_hold_timeout=on_hold_timeout,
                quantity=quantity,
                session=session,
            )
        elif pg_admin_username is not None or rid:
            await assert_reseller_can_deliver(
                pg_admin_username=pg_admin_username,
                pg_role_id=pg_role_id,
                data_limit=data_limit,
                expire_ts=expire_ts,
                hwid_limit=hwid_limit,
                from_template=from_template,
                template_id=template_id,
                on_hold_timeout=on_hold_timeout,
                quantity=quantity,
                session=session,
                reseller_user_id=rid,
            )
        elif staff is not None:
            await assert_can_create_user(
                staff,
                data_limit=data_limit,
                expire_ts=expire_ts,
                hwid_limit=hwid_limit,
                from_template=from_template,
                template_id=template_id,
                on_hold_timeout=on_hold_timeout,
                quantity=quantity,
                session=session,
            )
    except PgQuotaError as e:
        raise _wrap(e) from e


async def assert_provision_renew(
    session: AsyncSession,
    *,
    staff: dict | None = None,
    reseller_user_id: int | None = None,
    pg_admin_username: str | None = None,
    pg_role_id: int | None = None,
    data_limit: int | None = None,
    expire_ts: int | None = None,
    hwid_limit: int | None = None,
    from_template: bool = False,
    to_on_hold: bool = False,
) -> None:
    """Gate for renewals / template re-apply (``to_on_hold``: the renewal moves the user to on-hold).

    ``hwid_limit`` is the device limit the renewal writes; ``None`` leaves the user's own.
    """
    rid = reseller_user_id
    if rid is None and staff is not None:
        rid = reseller_id_from_staff(staff)

    try:
        await assert_billing_allows_provision(session, reseller_user_id=rid)
    except BillingError as e:
        raise _wrap(e) from e

    try:
        if staff is not None and pg_admin_username is None:
            if from_template:
                await assert_can_mutate_owned_users(staff, session=session)
            else:
                await assert_can_modify_user(
                    staff,
                    data_limit=data_limit,
                    expire_ts=expire_ts,
                    hwid_limit=hwid_limit,
                    data_limit_changed=data_limit is not None,
                    expire_changed=expire_ts is not None,
                    hwid_changed=hwid_limit is not None,
                    to_on_hold=to_on_hold,
                    session=session,
                )
        else:
            await assert_reseller_can_renew(
                pg_admin_username=pg_admin_username,
                pg_role_id=pg_role_id,
                data_limit=data_limit,
                expire_ts=expire_ts,
                hwid_limit=hwid_limit,
                from_template=from_template,
                to_on_hold=to_on_hold,
                session=session,
                reseller_user_id=rid,
            )
    except PgQuotaError as e:
        raise _wrap(e) from e


async def assert_provision_modify(
    session: AsyncSession,
    staff: dict,
    *,
    data_limit: int | None = None,
    expire_ts: int | None = None,
    hwid_limit: int | None = None,
    data_limit_changed: bool = False,
    expire_changed: bool = False,
    hwid_changed: bool = False,
) -> None:
    """Gate for PG user edit (volume / expire / HWID / plan-like changes)."""
    rid = reseller_id_from_staff(staff)
    # Only block when the mutation increases commitment (volume/time/device change)
    if data_limit_changed or expire_changed or hwid_changed:
        try:
            await assert_billing_allows_provision(session, reseller_user_id=rid)
        except BillingError as e:
            raise _wrap(e) from e
    try:
        await assert_can_modify_user(
            staff,
            data_limit=data_limit,
            expire_ts=expire_ts,
            hwid_limit=hwid_limit,
            data_limit_changed=data_limit_changed,
            expire_changed=expire_changed,
            hwid_changed=hwid_changed,
            session=session,
        )
    except PgQuotaError as e:
        raise _wrap(e) from e


def new_hold_key(prefix: str) -> str:
    """A one-off hold key for a create or change that has no order id to key it by."""
    return f"{prefix}:{uuid4().hex}"


async def hold_create_volume(
    session: AsyncSession,
    *,
    shop_id: int | None,
    data_limit: int | None,
    quantity: int = 1,
    key: str,
    audience: Audience = "admin",
    ttl: timedelta = HOLD_TTL,
) -> HeldVolume | None:
    """Hold the volume of ``quantity`` new users (``data_limit`` each, 0 unlimited) and commit."""
    per_user = None if data_limit is None or isinstance(data_limit, bool) else int(data_limit)
    count = max(1, int(quantity or 1))
    delta = None if per_user is None else (per_user * count if per_user > 0 else 0)
    try:
        return await hold_volume(session, shop_id=shop_id, delta_bytes=delta, key=key, audience=audience, ttl=ttl)
    except VolumeAllocationError as e:
        raise _wrap(e) from e


@dataclass(frozen=True, slots=True)
class VolumeNow:
    """A panel user's limit and use; a zero limit is unlimited."""

    limit: int
    used: int

    @property
    def left(self) -> int:
        return max(0, self.limit - self.used)

    def gain(self, *, new_limit: int, resets_usage: bool = False) -> int:
        """How much more the customer may use afterwards; negative when it is less."""
        return VolumeNow(new_limit, 0 if resets_usage else self.used).left - self.left


def volume_now(info: Mapping[str, Any]) -> VolumeNow:
    return VolumeNow(_positive(info.get("data_limit")), _positive(info.get("used_traffic")))


def _positive(raw: Any) -> int:
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0


async def _hold_change(
    session: AsyncSession, now: VolumeNow, *, shop_id: int, new_limit: int | None, resets_usage: bool, key: str,
    audience: Audience,
) -> HeldVolume | None:
    """``new_limit`` None is unknown and 0 a switch to unlimited; both are refused while gated."""
    delta = new_limit
    if new_limit is not None and new_limit > 0:
        delta = now.gain(new_limit=new_limit, resets_usage=resets_usage)
        if delta <= 0:
            # Nothing is added. If an earlier try with this key is still held, the panel already has its volume.
            earlier = HeldVolume(shop_id=shop_id, key=key[:96])
            await grant_volume_hold(session, earlier)
            return earlier
    try:
        return await hold_volume(session, shop_id=shop_id, delta_bytes=delta, key=key, audience=audience)
    except VolumeAllocationError as e:
        raise _wrap(e) from e


async def hold_user_change(
    session: AsyncSession, pg: Any, pg_user_id: int, *, shop_id: int | None, new_limit: int | None,
    resets_usage: bool = False, key: str, audience: Audience = "admin",
) -> HeldVolume | None:
    """Hold what a new limit, or usage set back to zero, lets one customer use on top of what it has left.

    It is worked out from the user on the panel as it is now, so an earlier try that did reach the
    panel is not held twice. A change that leaves the customer with less holds nothing.
    """
    if not shop_id:
        return None
    try:
        with uncached_reads():
            info = await pg.get_user_by_id(int(pg_user_id))
    except Exception:
        logger.warning("volume gate: user %s is unreadable", pg_user_id, exc_info=True)
        info = None
    if not isinstance(info, Mapping):
        if await shop_is_gated(session, int(shop_id)):
            raise ProvisionError(CUSTOMER_UNAVAILABLE_MSG if audience == "customer" else USER_UNREADABLE)
        info = {}
    return await _hold_change(
        session, volume_now(info), shop_id=int(shop_id), new_limit=new_limit, resets_usage=resets_usage, key=key,
        audience=audience,
    )


async def shop_of_user(session: AsyncSession, staff: Mapping[str, Any] | None, info: Mapping[str, Any]) -> int | None:
    """The shop whose limit a panel user counts against: the staff's own, or for the platform the user's owner's."""
    own = reseller_id_from_staff(dict(staff or {}))
    if own:
        return int(own)
    return await session.scalar(
        select(ResellerProfile.user_id)
        .where(func.lower(ResellerProfile.pg_admin_username) == (pg_user_owner_username(info) or None)).limit(1)
    )


async def hold_reenable(session: AsyncSession, info: Mapping[str, Any], *, shop_id: int | None, key: str) -> HeldVolume | None:
    """Hold what a cancelled customer may use again when staff switch it on; anyone else is still counted."""
    now = volume_now(info)
    if not shop_id or not now.left or not is_switched_off(info):
        return None
    is_cancelled = await session.scalar(
        select(UserService.id).where(
            UserService.shop_id == int(shop_id), UserService.pg_user_id == int(info.get("id") or 0),
            UserService.is_cancelled.is_(True), still_on_panel(),
        ).limit(1)
    )
    if is_cancelled is None:
        return None
    try:
        return await hold_volume(session, shop_id=int(shop_id), delta_bytes=now.left, key=key)
    except VolumeAllocationError as e:
        raise _wrap(e) from e


async def hold_usage_reset(
    session: AsyncSession, info: Mapping[str, Any], *, shop_id: int | None, key: str
) -> HeldVolume | None:
    """Hold what a user gets back when its usage is set to zero; an unlimited user gets nothing."""
    now = volume_now(info)
    if not shop_id or not now.limit:
        return None
    return await _hold_change(
        session, now, shop_id=int(shop_id), new_limit=now.limit, resets_usage=True, key=key, audience="admin"
    )


async def template_limit_if_gated(session: AsyncSession, shop_id: int, pg: Any, template_id: int) -> int | None:
    """A user template's data limit; read from the panel only when the shop's volume is gated.

    None (unknown) is refused by the gate, so a failed read never sells an unknown volume.
    """
    if not await shop_is_gated(session, int(shop_id)):
        return 0
    try:
        template = await pg.get_user_template(int(template_id))
    except Exception:
        logger.warning("template limit read failed template=%s", template_id, exc_info=True)
        return None
    raw = template.get("data_limit") if isinstance(template, dict) else None
    return int(raw) if isinstance(raw, int) and not isinstance(raw, bool) and raw >= 0 else None


async def hold_plan_create(
    session: AsyncSession,
    *,
    shop_id: int | None,
    pg: Any,
    template_id: int | None,
    data_limit: int | None,
    quantity: int = 1,
    key: str,
    audience: Audience = "admin",
    ttl: timedelta = HOLD_TTL,
) -> HeldVolume | None:
    """Hold the volume of new users made from a plan or template (``data_limit`` None is unlimited)."""
    if not shop_id:
        return None
    if template_id:
        per_user = await template_limit_if_gated(session, int(shop_id), pg, int(template_id))
    else:
        per_user = int(data_limit or 0)
    return await hold_create_volume(
        session, shop_id=int(shop_id), data_limit=per_user, quantity=quantity, key=key, audience=audience, ttl=ttl,
    )


async def settle_failed_hold(
    session: AsyncSession, hold: HeldVolume | None, exc: BaseException, *, panel_touched: bool
) -> None:
    """After a failure: free the hold when nothing reached the panel or the panel refused.

    Any other failure may have granted the volume, so the hold is left to expire.
    """
    if hold is None or (panel_touched and not is_hard_panel_rejection(exc)):
        return
    try:
        await release_volume_hold(session, hold)
        await session.commit()
    except SQLAlchemyError:
        # The hold expires on its own; counting it a little longer only fails closed.
        logger.warning("volume hold release failed key=%s", hold.key, exc_info=True)
        await rollback_quiet(session)


async def hold_staff_create(
    session: AsyncSession, staff: dict | None, *, pg: Any, template_id: int | None, data_limit: int | None
) -> HeldVolume | None:
    """Hold a panel-page create of the staff's shop."""
    return await hold_plan_create(
        session, shop_id=reseller_id_from_staff(staff), pg=pg, template_id=template_id,
        data_limit=data_limit, key=new_hold_key("pg-create"),
    )


async def hold_staff_edit(
    session: AsyncSession, staff: dict | None, current: Mapping[str, Any], *, pg: Any, new_limit: int | None
) -> HeldVolume | None:
    """Hold a panel-page volume change of ``current`` before the panel write."""
    return await hold_user_change(
        session, pg, int(current["id"]), shop_id=await shop_of_user(session, staff, current), new_limit=new_limit,
        key=new_hold_key("pg-edit"),
    )


async def finish_staff_edit(session: AsyncSession, hold: HeldVolume | None, *, pg_user_id: int, data_limit: int) -> None:
    """Write an edit's new limit into the shop's local service row, when there is one."""
    if hold is None:
        return
    await record_service_limit(session, shop_id=hold.shop_id, pg_user_id=pg_user_id, data_limit=data_limit)
    await grant_volume_hold(session, hold)
    await session.commit()
