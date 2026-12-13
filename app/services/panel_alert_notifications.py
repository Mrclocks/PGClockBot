"""Telegram pushes for panel alerts that otherwise only show up when somebody opens the panel.

An alert is a *state* (a new version exists, a shop is close to its capacity, failed deliveries are
waiting), not an event, so every state is kept in ``panel_alert_states`` and a message is sent only
when it turns on, grows or changes, never on every check. Recipients and the on/off switches are the
ordinary notification settings (``notify_panel_*``); this module only decides *whether* to send.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from aiogram.types import InputRichMessage
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DeliveryFailure, PanelAlertState
from app.services.formatting import format_bytes
from app.services.numbers import to_fa_digits
from app.services.date_display import format_date
from app.services.rich_report import RichSection, build_rich_report
from app.services.ssl_renewal import days_left, managed_domain, parse_expiry

logger = logging.getLogger(__name__)

ALERT_UPDATE = "update"
ALERT_CAPACITY = "capacity"
ALERT_FAILURES = "delivery_failures"
ALERT_PANEL_MISSING = "panel_missing"
ALERT_SSL_EXPIRY = "ssl_expiry"

UPDATE_PAGE_PATH = "/update"
UPDATE_BUTTON_LABEL = "🔄 رفتن به صفحه آپدیت"

KEY_UPDATE = "notify_panel_update"
KEY_CAPACITY = "notify_panel_capacity"
KEY_FAILURES = "notify_panel_delivery_failures"
KEY_PANEL_MISSING = "notify_service_panel_missing"
KEY_SSL_EXPIRY = "notify_ssl_expiry"

SSL_ALERT_DAYS = 14
SSL_PAGE_PATH = "/settings?tab=ssl"
SSL_BUTTON_LABEL = "🔒 رفتن به تنظیمات SSL"
SSL_TITLE = "گواهی SSL پنل رو به انقضاست"
SSL_PENDING_TEXT = "تمدید خودکار هنوز انجام نشده است."
SSL_NEXT_STEP = "از تنظیمات ← SSL گواهی را تمدید کنید یا از منوی اسکریپت روی سرور."

PLATFORM_SCOPE = "platform"
REPEAT_AFTER = timedelta(hours=6)  # a growing alert is repeated at most this often
CAPACITY_RECHECK = timedelta(minutes=30)
CAPACITY_HYSTERESIS_PCT = 5.0
DEFAULT_CAPACITY_WARN_PCT = 80.0
CAPACITY_TITLE_WORDS = "ظرفیت پنل فروشگاه رو به پایان است"
CAPACITY_NEXT_STEP = "از وب‌پنل ← خانه وضعیت سهمیه را بررسی کنید."
TRAFFIC_LEFT_LABEL = "🔋 حجم باقی‌مانده"
USERS_LEFT_LABEL = "👥 کاربر قابل ساخت"


@dataclass(frozen=True, slots=True)
class Signal:
    """One alert state with the message to send when it is worth announcing."""

    shop_id: int | None
    alert: str
    notify_key: str
    count: int
    text: str
    path: str  # panel page the button opens (platform path; shops get their own settings page)
    fingerprint: str = ""
    # Quiet period after any announcement, also across a clear and a return; ``None`` keeps the default rules.
    min_interval: timedelta | None = None
    button_label: str = ""  # text of the panel button; empty uses the generic label
    # The same alert as a rich message; ``text`` is sent where Telegram refuses it.
    rich: InputRichMessage | None = field(default=None, compare=False)


def scope_key(shop_id: int | None) -> str:
    return PLATFORM_SCOPE if shop_id is None else f"shop:{int(shop_id)}"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime | None) -> datetime | None:
    return value if value is None or value.tzinfo else value.replace(tzinfo=timezone.utc)


async def _state(session: AsyncSession, scope: str, alert: str) -> PanelAlertState | None:
    return await session.scalar(
        select(PanelAlertState).where(PanelAlertState.scope_key == scope, PanelAlertState.alert == alert)
    )


async def claim_signal(session: AsyncSession, signal: Signal, *, now: datetime | None = None) -> bool:
    """Decide atomically whether ``signal`` must be sent now; the caller sends only on ``True``.

    A signal is sent when the alert turns on, its count grows or its fingerprint changes. While it
    stays on, a growing alert is repeated at most every ``REPEAT_AFTER``. When it turns off the state
    is cleared so the next occurrence is announced again, unless the signal's ``min_interval`` since
    the last announcement has not passed yet.
    """
    now = now or _utcnow()
    if signal.count <= 0:
        await clear_signal(session, signal)
        return False
    scope = scope_key(signal.shop_id)
    row = await _state(session, scope, signal.alert)
    if row is None:
        session.add(PanelAlertState(
            scope_key=scope, alert=signal.alert, active=True, last_count=signal.count,
            fingerprint=signal.fingerprint, notified_at=now,
        ))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()  # another worker announced it first
            return False
        return True
    changed = (not row.active) or signal.count > row.last_count or signal.fingerprint != row.fingerprint
    if not changed:
        return False
    notified_at = _aware(row.notified_at)
    if notified_at and signal.min_interval is not None and now - notified_at < signal.min_interval:
        return False
    if row.active and signal.fingerprint == row.fingerprint and notified_at and now - notified_at < REPEAT_AFTER:
        return False
    result = await session.execute(
        update(PanelAlertState)
        .where(
            PanelAlertState.id == row.id,
            PanelAlertState.active == row.active,
            PanelAlertState.last_count == row.last_count,
            PanelAlertState.fingerprint == row.fingerprint,
        )
        .values(active=True, last_count=signal.count, fingerprint=signal.fingerprint, notified_at=now),
        execution_options={"synchronize_session": False},
    )
    await session.commit()
    return result.rowcount == 1


async def clear_signal(session: AsyncSession, signal: Signal) -> bool:
    """Turn an announced alert off; True when it was on (its last message should go).

    A plain read first, so the common «still off» case writes nothing; the update itself is
    conditional, so two runs cannot both clear the same alert.
    """
    row = await _state(session, scope_key(signal.shop_id), signal.alert)
    if row is None or not row.active:
        return False
    result = await session.execute(
        update(PanelAlertState)
        .where(PanelAlertState.id == row.id, PanelAlertState.active.is_(True))
        .values(active=False, last_count=0, fingerprint=""),
        execution_options={"synchronize_session": False},
    )
    await session.commit()
    return result.rowcount == 1


async def release_signal(session: AsyncSession, signal: Signal) -> None:
    """Nobody received the message: forget it was sent so the next check tries again."""
    await session.execute(
        update(PanelAlertState)
        .where(PanelAlertState.scope_key == scope_key(signal.shop_id), PanelAlertState.alert == signal.alert)
        .values(active=False, notified_at=None),
        execution_options={"synchronize_session": False},
    )
    await session.commit()


async def capacity_due(session: AsyncSession, shop_ids: list[int], *, now: datetime | None = None, limit: int = 50) -> list[int]:
    """Shops whose capacity has not been checked for ``CAPACITY_RECHECK`` (never-checked first)."""
    now = now or _utcnow()
    rows = (
        await session.execute(
            select(PanelAlertState.scope_key, PanelAlertState.checked_at).where(PanelAlertState.alert == ALERT_CAPACITY)
        )
    ).all()
    checked = {key: _aware(at) for key, at in rows}
    due = [sid for sid in shop_ids if (at := checked.get(scope_key(sid))) is None or now - at >= CAPACITY_RECHECK]
    due.sort(key=lambda sid: checked.get(scope_key(sid)) or datetime.min.replace(tzinfo=timezone.utc))
    return due[:limit]


async def mark_capacity_checked(session: AsyncSession, shop_id: int, *, now: datetime | None = None) -> None:
    now = now or _utcnow()
    scope = scope_key(shop_id)
    row = await _state(session, scope, ALERT_CAPACITY)
    if row is None:
        session.add(PanelAlertState(scope_key=scope, alert=ALERT_CAPACITY, checked_at=now))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
        return
    await session.execute(
        update(PanelAlertState).where(PanelAlertState.id == row.id).values(checked_at=now),
        execution_options={"synchronize_session": False},
    )
    await session.commit()


async def failure_signals(session: AsyncSession) -> list[Signal]:
    """Open failed deliveries per owner (platform or shop), one count per order."""
    rows = (
        await session.execute(
            select(DeliveryFailure.reseller_id, func.count(func.distinct(DeliveryFailure.order_id)))
            .where(DeliveryFailure.resolved_at.is_(None))
            .group_by(DeliveryFailure.reseller_id)
        )
    ).all()
    counts = {(int(rid) if rid else None): int(n) for rid, n in rows}
    # Owners that had a signal before but have no failures now must be cleared, so they are listed too.
    known = (
        await session.execute(
            select(PanelAlertState.scope_key).where(PanelAlertState.alert == ALERT_FAILURES, PanelAlertState.active.is_(True))
        )
    ).scalars().all()
    for key in known:
        owner = None if key == PLATFORM_SCOPE else int(key.split(":", 1)[1])
        counts.setdefault(owner, 0)
    return [
        Signal(
            shop_id=owner, alert=ALERT_FAILURES, notify_key=KEY_FAILURES, count=count,
            text=failures_text(count), path="/finance?tab=delivery",
        )
        for owner, count in counts.items()
    ]


def failures_text(count: int) -> str:
    return f"📦 <b>{int(count)}</b> تحویل ناموفق در انتظار بررسی است.\nاز مالی ← تحویل ناموفق ادامه تحویل بدهید یا از لیست حذف کنید."


def update_signal(info: dict | None) -> Signal | None:
    if not info:
        return None
    available = bool(info.get("update_available"))
    remote = str(info.get("remote_version") or "")
    local = str(info.get("version") or "")
    text = (
        f"🔔 نسخه جدید پنل آماده است: <code>{html.escape(remote)}</code>\n"
        f"نسخه فعلی: <code>{html.escape(local)}</code>\nاز تنظیمات ← آپدیت می‌توانید به‌روزرسانی کنید."
    )
    return Signal(
        shop_id=None, alert=ALERT_UPDATE, notify_key=KEY_UPDATE, count=1 if available else 0,
        text=text, path=UPDATE_PAGE_PATH, fingerprint=remote[:64], button_label=UPDATE_BUTTON_LABEL,
    )


@dataclass(frozen=True, slots=True)
class CapacityLeft:
    """What the shop's panel admin can still use: bytes and users, ``None`` where nothing is limited."""

    traffic: int | None = None
    users: int | None = None


def _capacity_meters(admin: dict | None) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """``((used_users, max_users), (used_traffic, data_limit))`` of the admin; a limit of 0 is unlimited."""
    from app.services.pg_quota import _as_int, extract_admin_capacity

    if not isinstance(admin, dict):
        return None
    role = admin.get("role") if isinstance(admin.get("role"), dict) else None
    data_limit, max_users = extract_admin_capacity(admin, role)
    used_users = _as_int(admin.get("total_users")) or _as_int(admin.get("users_count")) or 0
    used_traffic = _as_int(admin.get("used_traffic")) or _as_int(admin.get("traffic_used")) or 0
    return (used_users, max_users), (used_traffic, data_limit)


def capacity_percent(admin: dict | None) -> float | None:
    """Highest used share of the admin's user and traffic limits, ``None`` when nothing is limited."""
    meters = _capacity_meters(admin)
    if meters is None:
        return None
    shares = [100.0 * used / limit for used, limit in meters if limit > 0]
    return max(shares) if shares else None


def capacity_left(admin: dict | None) -> CapacityLeft:
    meters = _capacity_meters(admin)
    if meters is None:
        return CapacityLeft()
    (used_users, max_users), (used_traffic, data_limit) = meters
    return CapacityLeft(
        traffic=max(0, data_limit - used_traffic) if data_limit > 0 else None,
        users=max(0, max_users - used_users) if max_users > 0 else None,
    )


def _capacity_rows(left: CapacityLeft) -> list[tuple[str, str]]:
    rows = []
    if left.traffic is not None:
        rows.append((TRAFFIC_LEFT_LABEL, format_bytes(left.traffic)))
    if left.users is not None:
        rows.append((USERS_LEFT_LABEL, str(left.users)))
    return rows


def capacity_signal(
    shop_id: int, percent: float | None, threshold: float, *, left: CapacityLeft | None = None
) -> Signal | None:
    """``None`` means «leave the state as it is» (inside the hysteresis band).

    The message says what is left of each limited meter, not how much was used of it.
    """
    if percent is None or percent < threshold - CAPACITY_HYSTERESIS_PCT:
        count = 0
    elif percent >= threshold:
        count = 1
    else:
        return None
    rows = _capacity_rows(left or CapacityLeft())
    lines = [f"⚠️ <b>{CAPACITY_TITLE_WORDS}</b>"]
    lines += [f"{label}: <b>{to_fa_digits(value)}</b>" for label, value in rows]
    lines.append(CAPACITY_NEXT_STEP)
    rich = build_rich_report(f"⚠️ {CAPACITY_TITLE_WORDS}", [RichSection(rows=list(rows))], footer=CAPACITY_NEXT_STEP)
    return Signal(
        shop_id=shop_id, alert=ALERT_CAPACITY, notify_key=KEY_CAPACITY, count=count,
        text="\n".join(lines), path="/home", rich=rich if rows else None,
    )


def certificate_signal(meta: dict, now: datetime) -> Signal:
    """The panel certificate is close to expiry and automatic renewal has not fixed it yet.

    The count grows by one each day left, so the alert repeats daily (within ``REPEAT_AFTER``)
    until the certificate is renewed, which turns it off.
    """
    domain = managed_domain(meta)
    expiry = parse_expiry(meta.get("expires_at"))
    left = days_left(expiry, now) if domain else None
    count = SSL_ALERT_DAYS + 1 - left if left is not None and left <= SSL_ALERT_DAYS else 0
    when = format_date(expiry) if expiry else "نامشخص"
    left_text = "منقضی شده" if left is not None and left < 0 else f"{to_fa_digits(max(left or 0, 0))} روز"
    reason = str(meta.get("renew_error") or "") or SSL_PENDING_TEXT
    rows = [("🌐 دامنه", domain), ("📅 انقضا", when), ("⏳ باقی‌مانده", left_text)]
    text = "\n".join(
        [f"🔒 <b>{SSL_TITLE}</b>"]
        + [f"{label}: <b>{html.escape(str(value))}</b>" for label, value in rows]
        + [html.escape(reason), SSL_NEXT_STEP]
    )
    rich = build_rich_report(f"🔒 {SSL_TITLE}", [RichSection(rows=list(rows), lines=[reason])], footer=SSL_NEXT_STEP)
    return Signal(
        shop_id=None, alert=ALERT_SSL_EXPIRY, notify_key=KEY_SSL_EXPIRY, count=max(count, 0), text=text,
        path=SSL_PAGE_PATH, fingerprint=str(meta.get("expires_at") or "")[:64],
        button_label=SSL_BUTTON_LABEL, rich=rich,
    )
