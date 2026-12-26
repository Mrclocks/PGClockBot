"""Emergency service: a little free traffic and time for a customer whose service ran out.

The customer asks from the service's «⚙️ بیشتر»; staff approve (or the desk approves
automatically). Approval reads the panel, saves the absolute expiry and data limit it will write,
claims the request and commits, and only then calls the panel. The targets are absolute, so a
retry after a lost answer writes the same numbers and never gives the gift twice. A lost answer
moves the request to ``review``; staff retry it (same targets), never reject it blind.
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, Order, OrderStatus, ServiceEmergency, UserService, WalletTransaction
from app.services.account_hold_guard import defer_reenable_to_holds
from app.services.formatting import format_toman, parse_expire
from app.services.numbers import to_fa_digits
from app.services.panel_identity import for_service
from app.services.pasarguard import PasarGuardError, get_pg, get_pg_for_reseller
from app.services.provision_gate import ProvisionError, hold_user_change
from app.services.service_emergency_settings import SHOPS_KEY, EmergencyPolicy, emergency_policy
from app.services.service_freeze import can_be_frozen, has_open_order, is_on_paid_plan, open_freeze
from app.services.service_scope import service_shop_id
from app.services.service_hold_guard import SERVICE_HELD_REFUSAL, is_service_admin_held
from app.services.switched_off import SERVICE_OFF, is_switched_off
from app.services.users import get_setting
from app.services.volume_allocation import HeldVolume, grant_volume_hold, release_volume_hold
from app.services.wallet import credit_wallet, debit_wallet, get_wallet_balance

logger = logging.getLogger(__name__)

STATUS_PENDING = "pending"
STATUS_APPLYING = "applying"
STATUS_APPLIED = "applied"
STATUS_REJECTED = "rejected"
STATUS_REVIEW = "review"
OPEN_STATUSES = (STATUS_PENDING, STATUS_APPLYING, STATUS_REVIEW)
# Requests that used the service's turn: a rejected one does not.
COUNTED_STATUSES = (*OPEN_STATUSES, STATUS_APPLIED)
STATUS_LABELS = {
    STATUS_PENDING: "منتظر تأیید",
    STATUS_APPLYING: "در حال اعمال",
    STATUS_APPLIED: "اعمال‌شده",
    STATUS_REJECTED: "ردشده",
    STATUS_REVIEW: "نیاز به بررسی",
}
AUTO_ACTOR = "auto"
GIB = 1024**3
APPLY_LEASE = timedelta(minutes=5)
LIST_LIMIT = 50
NOTE_MAX = 255
# Namespace for ``pg_advisory_xact_lock(namespace, shop)``; any constant unique to this module.
_LOCK_NAMESPACE = 4_917
PANEL_DOWN = "پنل الان پاسخ نداد؛ چند دقیقهٔ دیگر دوباره امتحان کنید"
NOT_FOUND = "درخواست پیدا نشد"


class EmergencyError(ValueError):
    """A rule the customer or staff must see (Persian, safe to show)."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def desk_policy(session: AsyncSession, ui: Mapping[str, Any], shop_id: int | None) -> EmergencyPolicy:
    """The desk's policy; a shop's is off unless the Owner allows shops."""
    if shop_id is None:
        return emergency_policy(ui)
    # 0 pins the platform's setting; None would read the settings of the bot in use.
    allowed = str(await get_setting(session, SHOPS_KEY, "0", reseller_id=0)).strip() == "1"
    return emergency_policy(ui, shops_allowed=allowed)


async def _panel(session: AsyncSession, shop_id: int | None, service: UserService):
    return for_service(await get_pg_for_reseller(session, shop_id) if shop_id else get_pg(), service)


async def shows_button(session: AsyncSession, service: UserService, policy: EmergencyPolicy) -> bool:
    """Whether the service's «⚙️ بیشتر» offers «سرویس اضطراری»; the request checks the panel itself."""
    # Cheap checks first: an off desk or a service it cannot serve needs no plan lookup.
    if not policy.enabled or not can_be_frozen(service) or not policy.allows_plan(service.plan_id):
        return False
    return await is_on_paid_plan(session, service)


async def _owned_service(session: AsyncSession, user: BotUser, service_id: int, shop_id: int | None) -> UserService:
    service = await session.get(UserService, int(service_id))
    if service is None or int(service.bot_user_id) != int(user.id) or user.is_blocked:
        raise EmergencyError("سرویس یافت نشد")
    if await service_shop_id(session, service) != shop_id:
        raise EmergencyError("سرویس یافت نشد")
    return service


async def _paid_orders(session: AsyncSession, user_id: int, shop_id: int | None) -> int:
    shop = Order.reseller_id.is_(None) if shop_id is None else Order.reseller_id == int(shop_id)
    count = await session.scalar(select(func.count(Order.id)).where(
        Order.user_id == int(user_id), shop, Order.status == OrderStatus.DELIVERED.value, Order.amount > 0,
    ))
    return int(count or 0)


async def _used_turn_recently(session: AsyncSession, service_id: int, days: int, now: datetime) -> bool:
    found = await session.scalar(select(ServiceEmergency.id).where(
        ServiceEmergency.service_id == int(service_id), ServiceEmergency.status.in_(COUNTED_STATUSES),
        ServiceEmergency.created_at >= now - timedelta(days=days),
    ).limit(1))
    return found is not None


async def _check_eligible(
    session: AsyncSession, user: BotUser, service: UserService, policy: EmergencyPolicy, shop_id: int | None,
    now: datetime,
) -> None:
    if not policy.enabled:
        raise EmergencyError("سرویس اضطراری در این فروشگاه فعال نیست")
    if not await shows_button(session, service, policy):
        raise EmergencyError("سرویس اضطراری برای این سرویس فعال نیست")
    if await open_freeze(session, int(service.id)) is not None:
        raise EmergencyError("این سرویس متوقف است")
    if await is_service_admin_held(session, int(service.id)):
        raise EmergencyError(SERVICE_HELD_REFUSAL)
    if await has_open_order(session, int(service.id)):
        raise EmergencyError("یک سفارش روی این سرویس در حال انجام است؛ همان را تمام کنید")
    if await _used_turn_recently(session, int(service.id), policy.cooldown_days, now):
        raise EmergencyError(f"هر سرویس هر {to_fa_digits(policy.cooldown_days)} روز یک بار سرویس اضطراری می‌گیرد")
    if await _paid_orders(session, int(user.id), shop_id) < policy.min_orders:
        raise EmergencyError("سرویس اضطراری برای مشتریانی است که پیش‌تر خرید کرده‌اند")


def _ran_out(info: Mapping[str, Any], now: datetime) -> bool:
    """The panel says the service has no time or no traffic left."""
    if str(info.get("status") or "").lower() in {"expired", "limited"}:
        return True
    expire = parse_expire(info.get("expire") or info.get("expire_date"))
    if expire is not None and expire <= now:
        return True
    limit, used = int(info.get("data_limit") or 0), int(info.get("used_traffic") or 0)
    return limit > 0 and used >= limit


async def _read_panel(session: AsyncSession, service: UserService, shop_id: int | None) -> dict:
    # End the read transaction first: none stays open across the panel call.
    await session.commit()
    try:
        info = await (await _panel(session, shop_id, service)).get_user_by_id(int(service.pg_user_id), use_cache=False)
    except (PasarGuardError, httpx.HTTPError, TimeoutError) as exc:
        raise EmergencyError(PANEL_DOWN) from exc
    if not isinstance(info, dict) or int(info.get("id") or 0) != int(service.pg_user_id):
        raise EmergencyError(PANEL_DOWN)
    return info


async def request_emergency(
    session: AsyncSession, user: BotUser, service_id: int, *, shop_id: int | None, ui: Mapping[str, Any],
    now: datetime | None = None,
) -> ServiceEmergency:
    """Record the customer's request (applied at once when the desk approves automatically)."""
    now = now or _now()
    policy = await desk_policy(session, ui, shop_id)
    service = await _owned_service(session, user, service_id, shop_id)
    await _check_eligible(session, user, service, policy, shop_id, now)
    if policy.price and await get_wallet_balance(session, user, shop_id=shop_id) < policy.price:
        raise EmergencyError(f"برای سرویس اضطراری {format_toman(policy.price)} موجودی کیف پول لازم است")
    info = await _read_panel(session, service, shop_id)
    if is_switched_off(info):
        raise EmergencyError(SERVICE_OFF)
    if not _ran_out(info, now):
        raise EmergencyError("سرویس شما هنوز حجم و زمان دارد")
    row = ServiceEmergency(
        service_id=int(service.id), shop_id=shop_id, user_id=int(user.id), status=STATUS_PENDING,
        gb=policy.gb, hours=policy.hours,
    )
    try:
        async with session.begin_nested():
            session.add(row)
            await session.flush()
    except IntegrityError:
        raise EmergencyError("برای این سرویس یک درخواست باز دارید") from None
    await session.commit()
    if policy.auto:
        try:
            return await approve_emergency(session, int(row.id), shop_id=shop_id, actor=AUTO_ACTOR, ui=ui, now=now)
        except EmergencyError:
            # Over the daily cap or the panel is down: the request waits for staff instead.
            logger.info("emergency auto-approve deferred request=%s", row.id, exc_info=True)
            await session.refresh(row)
    return row


def compute_targets(info: Mapping[str, Any], *, gb: int, hours: int, now: datetime) -> tuple[int | None, int | None]:
    """The absolute expiry and data limit to write; None leaves an unlimited value as it is."""
    expire = parse_expire(info.get("expire") or info.get("expire_date"))
    target_expire = None
    if expire is not None:
        target_expire = int(max(expire, now).timestamp()) + hours * 3600
    limit, used = int(info.get("data_limit") or 0), int(info.get("used_traffic") or 0)
    target_limit = None if limit <= 0 else max(limit, used) + gb * GIB
    if target_expire is None and target_limit is None:
        raise EmergencyError("این سرویس نامحدود است و سرویس اضطراری لازم ندارد")
    return target_expire, target_limit


async def _scoped(session: AsyncSession, emergency_id: int, shop_id: int | None) -> ServiceEmergency:
    row = await session.get(ServiceEmergency, int(emergency_id))
    if row is None or row.shop_id != shop_id:
        raise EmergencyError(NOT_FOUND)
    return row


async def _claim(
    session: AsyncSession, row: ServiceEmergency, *, targets: tuple[int | None, int | None], actor: str,
    policy: EmergencyPolicy, now: datetime,
) -> str:
    """Claim a pending request with its targets under the desk's daily cap; returns the lease token."""
    await session.execute(text("SELECT pg_advisory_xact_lock(:namespace, :shop)"),
                          {"namespace": _LOCK_NAMESPACE, "shop": int(row.shop_id or 0)})
    shop = ServiceEmergency.shop_id.is_(None) if row.shop_id is None else ServiceEmergency.shop_id == int(row.shop_id)
    today = await session.scalar(select(func.count(ServiceEmergency.id)).where(
        shop, or_(ServiceEmergency.status.in_((STATUS_APPLYING, STATUS_REVIEW)),
                  ServiceEmergency.applied_at >= now - timedelta(days=1)),
    ))
    if int(today or 0) >= policy.daily_cap:
        await session.rollback()
        raise EmergencyError("سقف سرویس اضطراری امروز این فروشگاه پر شده است")
    token = secrets.token_hex(16)
    result = await session.execute(
        update(ServiceEmergency)
        .where(ServiceEmergency.id == int(row.id), ServiceEmergency.status == STATUS_PENDING)
        .values(status=STATUS_APPLYING, target_expire=targets[0], target_data_limit=targets[1], lock_token=token,
                locked_until=now + APPLY_LEASE, decided_by=actor[:64], decided_at=now)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise EmergencyError("این درخواست در حال بررسی است یا بسته شده است")
    if not policy.price:
        await session.commit()
        return token
    customer = await session.get(BotUser, int(row.user_id))
    try:
        # One commit for the claim and the charge: a shortfall rolls both back and the request stays pending.
        await debit_wallet(session, customer, policy.price, f"سرویس اضطراری #{int(row.id)}"[:255],
                           shop_id=row.shop_id, commit=True, idempotency_key=charge_key(int(row.id)))
    except ValueError:
        await session.rollback()
        raise EmergencyError("موجودی کیف پول مشتری برای هزینهٔ سرویس اضطراری کافی نیست") from None
    return token


def charge_key(emergency_id: int) -> str:
    return f"emergency:{int(emergency_id)}"


async def _refund_charge(session: AsyncSession, row: ServiceEmergency) -> None:
    """Give back the charge of a request the panel proved it never applied (the user is gone); once only."""
    charge = await session.scalar(select(WalletTransaction).where(WalletTransaction.idempotency_key == charge_key(row.id)))
    if charge is None or int(charge.amount) >= 0:
        return
    customer = await session.get(BotUser, int(row.user_id))
    await credit_wallet(session, customer, -int(charge.amount), f"برگشت هزینهٔ سرویس اضطراری #{int(row.id)}"[:255],
                        shop_id=charge.reseller_id, commit=True, idempotency_key=f"emergency-refund:{int(row.id)}")


async def _reclaim(session: AsyncSession, row: ServiceEmergency, *, actor: str, now: datetime) -> str:
    """Take over a request whose answer was lost (``review``, or ``applying`` past its lease)."""
    token = secrets.token_hex(16)
    result = await session.execute(
        update(ServiceEmergency)
        .where(ServiceEmergency.id == int(row.id), or_(
            ServiceEmergency.status == STATUS_REVIEW,
            (ServiceEmergency.status == STATUS_APPLYING) & (ServiceEmergency.locked_until < now),
        ))
        .values(status=STATUS_APPLYING, lock_token=token, locked_until=now + APPLY_LEASE, decided_by=actor[:64])
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        await session.rollback()
        raise EmergencyError("این درخواست در حال اعمال است؛ کمی بعد دوباره ببینید")
    await session.commit()
    return token


async def _hold_gift(session: AsyncSession, row: ServiceEmergency, target_limit: int | None) -> HeldVolume | None:
    """Hold the gift's volume in the shop's limit; without room the request keeps its state.

    One key per request: a retry of a lost answer replaces the hold of the first try.
    """
    if target_limit is None or row.shop_id is None:
        return None
    service = await session.get(UserService, int(row.service_id))
    if service is None or service.is_cancelled or not service.pg_user_id:
        return None  # ``_apply`` closes such a request.
    try:
        return await hold_user_change(
            session, await _panel(session, row.shop_id, service), int(service.pg_user_id), shop_id=int(row.shop_id),
            new_limit=int(target_limit), key=charge_key(int(row.id)),
        )
    except ProvisionError as exc:
        raise EmergencyError(exc.message) from exc


async def _drop_unclaimed_hold(session: AsyncSession, row: ServiceEmergency, hold: HeldVolume | None) -> None:
    """Free the hold of a request that is still waiting; one that another staff member took keeps it."""
    await session.refresh(row)
    if row.status == STATUS_PENDING:
        await release_volume_hold(session, hold)
        await session.commit()


async def _write_panel(session: AsyncSession, row: ServiceEmergency, service: UserService) -> None:
    payload: dict[str, object] = {"status": "active"}
    if row.target_expire is not None:
        payload["expire"] = int(row.target_expire)
    if row.target_data_limit is not None:
        payload["data_limit"] = int(row.target_data_limit)
    # A held account keeps the user off: write the gift; the hold's release turns it on.
    if await defer_reenable_to_holds(session, [int(service.pg_user_id)]):
        payload.pop("status")
    await session.commit()
    await (await _panel(session, row.shop_id, service)).modify_user_by_id(int(service.pg_user_id), payload)


async def _finish(session: AsyncSession, row: ServiceEmergency, token: str, *, status: str, now: datetime,
                  note: str | None = None) -> None:
    values: dict[str, object] = {"status": status, "lock_token": None, "locked_until": None}
    if status == STATUS_APPLIED:
        values["applied_at"] = now
    if note:
        values["note"] = note[:NOTE_MAX]
    await session.execute(
        update(ServiceEmergency).where(ServiceEmergency.id == int(row.id), ServiceEmergency.lock_token == token)
        .values(**values).execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(row)


async def _apply(session: AsyncSession, row: ServiceEmergency, token: str, now: datetime,
                 hold: HeldVolume | None) -> ServiceEmergency:
    service = await session.get(UserService, int(row.service_id))
    if service is None or service.is_cancelled or not service.pg_user_id:
        await _finish(session, row, token, status=STATUS_REJECTED, now=now, note="سرویس دیگر وجود ندارد")
        await _refund_charge(session, row)
        return row
    try:
        await _write_panel(session, row, service)
    except PasarGuardError as exc:
        if exc.status_code == 404:
            await release_volume_hold(session, hold)
            await _finish(session, row, token, status=STATUS_REJECTED, now=now, note="کاربر در پنل پیدا نشد")
            await _refund_charge(session, row)
            return row
        await _finish(session, row, token, status=STATUS_REVIEW, now=now, note="پاسخ پنل نامعلوم بود")
        raise EmergencyError("نتیجهٔ پنل نامشخص است؛ درخواست برای تلاش دوباره نگه داشته شد") from exc
    except (httpx.HTTPError, TimeoutError, OSError) as exc:
        await _finish(session, row, token, status=STATUS_REVIEW, now=now, note="پاسخ پنل نامعلوم بود")
        raise EmergencyError("نتیجهٔ پنل نامشخص است؛ درخواست برای تلاش دوباره نگه داشته شد") from exc
    if row.target_expire:
        service.quota_expire_at = datetime.fromtimestamp(int(row.target_expire), tz=timezone.utc)
    await grant_volume_hold(session, hold)
    await _finish(session, row, token, status=STATUS_APPLIED, now=now)
    return row


async def approve_emergency(
    session: AsyncSession, emergency_id: int, *, shop_id: int | None, actor: str, ui: Mapping[str, Any],
    now: datetime | None = None,
) -> ServiceEmergency:
    """Apply a pending request, or retry one whose answer was lost with the same saved targets."""
    now = now or _now()
    row = await _scoped(session, emergency_id, shop_id)
    if row.status == STATUS_APPLIED:
        return row
    if row.status == STATUS_REJECTED:
        raise EmergencyError("این درخواست رد شده است")
    if row.status in (STATUS_REVIEW, STATUS_APPLYING):
        hold = await _hold_gift(session, row, row.target_data_limit)
        token = await _reclaim(session, row, actor=actor, now=now)
        await session.refresh(row)
        return await _apply(session, row, token, now, hold)
    service = await session.get(UserService, int(row.service_id))
    if service is None or not service.pg_user_id:
        raise EmergencyError("سرویس یافت نشد")
    targets = compute_targets(await _read_panel(session, service, shop_id), gb=row.gb, hours=row.hours, now=now)
    hold = await _hold_gift(session, row, targets[1])
    try:
        token = await _claim(session, row, targets=targets, actor=actor,
                             policy=await desk_policy(session, ui, shop_id), now=now)
    except EmergencyError:
        await _drop_unclaimed_hold(session, row, hold)
        raise
    await session.refresh(row)
    return await _apply(session, row, token, now, hold)


async def reject_emergency(
    session: AsyncSession, emergency_id: int, *, shop_id: int | None, actor: str, note: str = "",
) -> ServiceEmergency:
    """Turn down a pending request. A request in review may already be on the panel: it is retried, not rejected."""
    row = await _scoped(session, emergency_id, shop_id)
    result = await session.execute(
        update(ServiceEmergency)
        .where(ServiceEmergency.id == int(row.id), ServiceEmergency.status == STATUS_PENDING)
        .values(status=STATUS_REJECTED, decided_by=actor[:64], decided_at=_now(), note=(note.strip()[:NOTE_MAX] or None))
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(row)
    if result.rowcount != 1 and row.status != STATUS_REJECTED:
        raise EmergencyError("فقط درخواست منتظر تأیید را می‌توان رد کرد")
    return row


async def list_emergencies(
    session: AsyncSession, shop_id: int | None, *, before: int | None = None, limit: int = LIST_LIMIT,
) -> list[ServiceEmergency]:
    """The desk's requests, newest first, one keyset page (``before`` = the last id shown)."""
    shop = ServiceEmergency.shop_id.is_(None) if shop_id is None else ServiceEmergency.shop_id == int(shop_id)
    query = select(ServiceEmergency).where(shop)
    if before:
        query = query.where(ServiceEmergency.id < int(before))
    return list(await session.scalars(query.order_by(ServiceEmergency.id.desc()).limit(limit)))


async def open_count(session: AsyncSession, shop_id: int | None) -> int:
    shop = ServiceEmergency.shop_id.is_(None) if shop_id is None else ServiceEmergency.shop_id == int(shop_id)
    count = await session.scalar(select(func.count(ServiceEmergency.id)).where(
        shop, ServiceEmergency.status.in_((STATUS_PENDING, STATUS_REVIEW))))
    return int(count or 0)
