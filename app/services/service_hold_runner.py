"""Panel steps of a staff service hold; each is claimed in the database first and safe to repeat.

Applying: read the panel and save the time left (``applying`` -> ``disabling``), then disable the
user (``disabling`` -> ``held``). Release: read the panel and save the absolute expiry to write
(``releasing`` -> ``enabling``), then write it with the status the service had
(``enabling`` -> ``released``). Disabling twice changes nothing and the saved expiry is written
again as is, so the job retries any step whose outcome was unknown. No transaction is open
during a panel call.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, PgAdminSubscription, ResellerProfile, ServiceHold, UserService
from app.services.account_hold_guard import defer_reenable_to_account_holds
from app.services.customer_action_notices import NoticeTarget, notify_customers
from app.services.formatting import is_on_hold_status, parse_expire
from app.services.held_time import resume_expire_target
from app.services.panel_identity import for_service
from app.services.pasarguard import PasarGuardError, get_pg, get_pg_for_reseller
from app.services.service_hold_guard import (
    RESTORE_ACTIVE,
    STATUS_APPLYING,
    STATUS_CLOSED,
    STATUS_DISABLING,
    STATUS_ENABLING,
    STATUS_HELD,
    STATUS_RELEASED,
    STATUS_RELEASING,
)

logger = logging.getLogger(__name__)

JOB_BATCH = 50
RESTORE_ON_HOLD = "on_hold"
RELEASED_ACTION = "service_hold_release"
# Statuses the panel re-checks by itself once the user is active again (time or volume ran out).
REVIEWED_BY_PANEL = frozenset({"active", "expired", "limited"})


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _panel(session: AsyncSession, shop_id: int | None, service: UserService) -> Any:
    return for_service(await get_pg_for_reseller(session, shop_id) if shop_id else get_pg(), service)


def _is_gone(exc: BaseException) -> bool:
    return isinstance(exc, PasarGuardError) and getattr(exc, "status_code", None) == 404


async def _move(session: AsyncSession, row: ServiceHold, *, expected: str, to: str, **values: Any) -> bool:
    """Claim one transition; False when another worker or a staff action moved the row first."""
    result = await session.execute(
        update(ServiceHold).where(ServiceHold.id == int(row.id), ServiceHold.status == expected)
        .values(status=to, **values).execution_options(synchronize_session=False)
    )
    await session.commit()
    if result.rowcount != 1:
        return False
    row.status = to
    for key, value in values.items():
        setattr(row, key, value)
    return True


async def _close(session: AsyncSession, row: ServiceHold, *, expected: str) -> None:
    """End a hold whose service is gone, without turning anything on."""
    await _move(session, row, expected=expected, to=STATUS_CLOSED, released_at=_now())


def _service_is_gone(service: UserService | None) -> bool:
    return service is None or not service.pg_user_id or bool(service.is_cancelled)


def captured_time(info: Mapping[str, Any], now: datetime) -> dict[str, Any]:
    """What release restores, read from the panel before the user is turned off.

    An active, expired or out-of-volume user comes back active (the panel marks it expired or
    limited again by itself); an on-hold user comes back on hold; a user that was already off
    stays off. The time left is kept whenever the expiry is still ahead.
    """
    status = str(info.get("status") or "").strip().lower()
    if is_on_hold_status(status):
        restore = RESTORE_ON_HOLD
    elif status in REVIEWED_BY_PANEL:
        restore = RESTORE_ACTIVE
    else:
        restore = None
    expire = parse_expire(info.get("expire") or info.get("expire_date"))
    left = int((expire - now).total_seconds()) if expire is not None else 0
    if expire is None or left <= 0 or restore == RESTORE_ON_HOLD:
        return {"restore_status": restore, "remaining_seconds": None, "frozen_expire": None, "captured_at": None}
    return {
        "restore_status": restore, "remaining_seconds": left,
        "frozen_expire": int(expire.timestamp()), "captured_at": now,
    }


async def _capture(session: AsyncSession, row: ServiceHold) -> None:
    """Save the time left and what release restores; the user is still on, so a retry reads again."""
    service = await session.get(UserService, int(row.service_id))
    if _service_is_gone(service):
        await _close(session, row, expected=STATUS_APPLYING)
        return
    try:
        info = await (await _panel(session, row.shop_id, service)).get_user_by_id(int(row.pg_user_id))
    except PasarGuardError as exc:
        if _is_gone(exc):
            await _close(session, row, expected=STATUS_APPLYING)
            return
        raise
    if not isinstance(info, dict):
        raise ValueError("پاسخ پنل نامعتبر است")
    values = captured_time(info, _now())
    # A path that asked to turn the user on while the hold was being placed keeps that wish.
    if row.restore_status == RESTORE_ACTIVE:
        values["restore_status"] = RESTORE_ACTIVE
    await _move(session, row, expected=STATUS_APPLYING, to=STATUS_DISABLING, **values)


def _left_after_delay(row: ServiceHold, now: datetime) -> int | None:
    """Seconds left once disabled: a disable that came late does not give back the time used meanwhile."""
    if row.remaining_seconds is None:
        return None
    if row.captured_at is None:
        return int(row.remaining_seconds)
    captured = row.captured_at if row.captured_at.tzinfo else row.captured_at.replace(tzinfo=timezone.utc)
    used = max(0, int((now - captured).total_seconds()))
    return max(0, int(row.remaining_seconds) - used)


async def _disable(session: AsyncSession, row: ServiceHold) -> None:
    service = await session.get(UserService, int(row.service_id))
    if _service_is_gone(service):
        await _close(session, row, expected=STATUS_DISABLING)
        return
    pg = await _panel(session, row.shop_id, service)
    try:
        await pg.set_disabled_by_id(int(row.pg_user_id), True)
    except PasarGuardError as exc:
        if _is_gone(exc):
            await _close(session, row, expected=STATUS_DISABLING)
            return
        raise
    left = _left_after_delay(row, _now())
    # Once off, the saved seconds no longer run: drop the capture time so a later read keeps them.
    await _move(session, row, expected=STATUS_DISABLING, to=STATUS_HELD, remaining_seconds=left, captured_at=None)
    service.quota_status = "disabled"
    await session.commit()


async def shop_keeps_users_off(session: AsyncSession, shop_id: int | None) -> bool:
    """The shop is suspended for billing or its panel subscription ran out: its users stay off."""
    if not shop_id:
        return False
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)))
    if profile is None:
        return False
    if profile.billing_suspended_at is not None:
        return True
    uname = (profile.pg_admin_username or "").strip()
    if not uname:
        return False
    status = await session.scalar(
        select(PgAdminSubscription.access_status).where(PgAdminSubscription.pg_username == uname)
    )
    return status == "expired"


async def _claim_release(session: AsyncSession, row: ServiceHold) -> None:
    """Save the expiry release writes; waits while the shop's own suspension keeps its users off."""
    service = await session.get(UserService, int(row.service_id))
    if _service_is_gone(service):
        await _close(session, row, expected=STATUS_RELEASING)
        return
    if await shop_keeps_users_off(session, row.shop_id):
        return
    target = None
    if row.remaining_seconds is not None:
        try:
            info = await (await _panel(session, row.shop_id, service)).get_user_by_id(int(row.pg_user_id))
        except PasarGuardError as exc:
            if _is_gone(exc):
                await _close(session, row, expected=STATUS_RELEASING)
                return
            raise
        if not isinstance(info, dict):
            raise ValueError("پاسخ پنل نامعتبر است")
        target = resume_expire_target(
            remaining_seconds=int(row.remaining_seconds), frozen_expire=row.frozen_expire, info=info, now=_now()
        )
    await _move(session, row, expected=STATUS_RELEASING, to=STATUS_ENABLING, target_expire=target)


async def _release_payload(session: AsyncSession, row: ServiceHold) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if row.target_expire is not None:
        payload["expire"] = int(row.target_expire)
    restore = row.restore_status
    # An account or shop hold still keeps the user off: its own release turns it on.
    if restore and not await defer_reenable_to_account_holds(session, [int(row.pg_user_id)]):
        payload["status"] = restore
    await session.commit()
    return payload


async def _apply_release(session: AsyncSession, row: ServiceHold) -> bool:
    """Write the saved expiry and status; True once the hold is released."""
    service = await session.get(UserService, int(row.service_id))
    if _service_is_gone(service):
        await _close(session, row, expected=STATUS_ENABLING)
        return False
    payload = await _release_payload(session, row)
    if payload:
        try:
            await (await _panel(session, row.shop_id, service)).modify_user_by_id(int(row.pg_user_id), payload)
        except PasarGuardError as exc:
            if _is_gone(exc):
                await _close(session, row, expected=STATUS_ENABLING)
                return False
            raise
    if not await _move(session, row, expected=STATUS_ENABLING, to=STATUS_RELEASED, released_at=_now()):
        return False
    if "expire" in payload:
        target = int(payload["expire"])
        service.quota_expire_at = datetime.fromtimestamp(target, tz=timezone.utc) if target else None
    if "status" in payload:
        service.quota_status = str(payload["status"])
    await session.commit()
    await notify_released(session, row, service)
    return True


async def notify_released(session: AsyncSession, row: ServiceHold, service: UserService) -> None:
    telegram_id = await session.scalar(select(BotUser.telegram_id).where(BotUser.id == int(row.user_id)))
    if not telegram_id:
        return
    target = NoticeTarget(int(row.user_id), int(telegram_id), service.shop_id, service.pg_username or "", int(service.id))
    await notify_customers(session, [target], action=RELEASED_ACTION, reason="")


_STEPS = {
    STATUS_APPLYING: _capture,
    STATUS_DISABLING: _disable,
    STATUS_RELEASING: _claim_release,
}


async def advance(session: AsyncSession, row: ServiceHold) -> None:
    """Run the hold through every step the panel allows now; a failure leaves it for the job."""
    for _ in range(3):
        before = row.status
        if before == STATUS_ENABLING:
            await _apply_release(session, row)
            return
        step = _STEPS.get(before)
        if step is None:
            return
        await step(session, row)
        if row.status == before:
            return


async def advance_quietly(session: AsyncSession, row: ServiceHold) -> None:
    """``advance`` from a staff request: the claim is saved, so a panel failure is left to the job."""
    hold_id = int(row.id)
    try:
        await advance(session, row)
    except Exception:  # noqa: BLE001 - the claim is committed and every step is retried by the job
        logger.warning("service hold %s: panel step failed; the job retries", hold_id, exc_info=True)
        await session.rollback()
        # The rollback expired the row; reload the committed claim so the caller can read it.
        await session.refresh(row)


async def process_unfinished_holds(session: AsyncSession) -> int:
    """Retry every hold between steps; one bad row never stops the batch. Returns rows touched."""
    ids = list(await session.scalars(
        select(ServiceHold.id).where(
            ServiceHold.status.in_((STATUS_APPLYING, STATUS_DISABLING, STATUS_RELEASING, STATUS_ENABLING))
        ).order_by(ServiceHold.id).limit(JOB_BATCH)
    ))
    for hold_id in ids:
        try:
            row = await session.get(ServiceHold, int(hold_id), populate_existing=True)
            if row is not None:
                await advance(session, row)
        except Exception:  # noqa: BLE001 - per-row isolation in a background job; the row is retried
            logger.warning("service hold %s: step failed; retried on the next run", hold_id, exc_info=True)
            await session.rollback()
    return len(ids)

