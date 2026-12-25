"""Owner and shop work queue: what needs a person now, and the panel link check."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Plan,
    Ticket,
    UserService,
)
from app.services.link_errors import pasarguard_error_text
from app.services.nav_work_counts import count_queries
from app.services.numbers import to_fa_digits
from app.services.operator_queues import count_pending_receipts
from app.services.pasarguard import is_pg_permission_denied
from app.services.pg_read_resilience import PG_READ_UNAVAILABLE_MESSAGE, PgReadUnavailable
from app.services.service_scope import shop_services_clause
from app.services.ticket_scope import ticket_shop_clause

logger = logging.getLogger(__name__)


async def resolve_pg_open_url(session: AsyncSession, *, is_admin: bool) -> str:
    """External PasarGuard dashboard URL for quick-open button."""
    from app.config import get_settings, normalize_pg_base_url
    from app.services.resellers import get_reseller_pg_panel_base_url

    if is_admin:
        return normalize_pg_base_url(get_settings().pg_base_url or "")
    return await get_reseller_pg_panel_base_url(session)


async def check_pg_connection(
    *,
    reseller_user_id: int | None = None,
    session: AsyncSession | None = None,
    stats_max_age: float | None = None,
    allow_owner_fallback: bool = True,
) -> dict[str, Any]:
    """Lightweight PasarGuard reachability probe.

    ``stats_max_age`` lets a page reuse system stats it already read (the dashboard overview reads them
    just before); the live ``/home/pg-health`` endpoint leaves it unset.
    """
    try:
        if reseller_user_id and session is not None:
            from app.services.pasarguard import get_pg_for_reseller

            pg = await get_pg_for_reseller(session, int(reseller_user_id))
        elif allow_owner_fallback:
            from app.services.pasarguard import get_pg

            pg = get_pg()
        else:
            return {
                "ok": False,
                "error": "دسترسی به اتصال پنل مجاز نیست",
                "version": None,
                "base_url": None,
            }
        await pg.ensure_token()
        stats = None
        try:
            stats = await pg.get_system_stats(cache_max_age=stats_max_age)
        except Exception as exc:
            if not is_pg_permission_denied(exc):
                raise
            # Limited accounts cannot read server stats; a live self-read still
            # verifies connectivity. A stored token alone does not prove it.
            await pg.get_current_admin()
        version = None
        if isinstance(stats, dict):
            version = stats.get("version")
        return {
            "ok": True,
            "error": None,
            "version": str(version) if version else None,
            "base_url": getattr(pg, "base_url", None),
        }
    except PgReadUnavailable:
        return {
            "ok": None,
            "unchecked": True,
            "error": PG_READ_UNAVAILABLE_MESSAGE,
            "version": None,
            "base_url": None,
        }
    except Exception as exc:
        # The exception text may name the panel's internal address, so only its type is logged.
        logger.warning("PasarGuard connection check failed: %s", type(exc).__name__)
        return {
            "ok": False,
            "error": pasarguard_error_text(exc),
            "version": None,
            "base_url": None,
        }


# The work beside «مالی», in the order it is shown: key, words after the number, second line, page, tone.
_MONEY_WORK = (
    ("pending", "رسید در انتظار", "تأیید یا رد پرداخت‌ها", "/finance?tab=waiting", "warn"),
    ("delivery", "تحویل ناموفق", "پرداخت شده، ولی سرویس به مشتری نرسیده", "/finance?tab=delivery", "err"),
    ("cancellations", "درخواست لغو", "تأیید یا رد لغو سرویس", "/finance?tab=cancellations", "warn"),
    ("emergency", "سرویس اضطراری", "درخواست منتظر جواب", "/emergency", "warn"),
)


async def _money_work(session: AsyncSession, reseller_id: int | None) -> dict[str, int]:
    """The counts of ``_MONEY_WORK`` for one shop, by the same queries as the menu."""
    queries = count_queries(reseller_id)
    counts = {"pending": await count_pending_receipts(session, shop_id=reseller_id)}
    for key in ("delivery", "cancellations", "emergency"):
        _need, query = queries[key]
        counts[key] = int((await session.execute(query)).scalar() or 0)
    return counts


def _money_work_entries(counts: dict[str, int]) -> list[dict[str, Any]]:
    return [
        {"key": key, "title": f"{to_fa_digits(counts[key])} {words}", "detail": detail, "href": href, "tone": tone}
        for key, words, detail, href, tone in _MONEY_WORK if counts[key]
    ]


async def build_action_center(
    session: AsyncSession,
    *,
    reseller_id: int | None = None,
    expire_days: int = 3,
) -> dict[str, Any]:
    """What waits for a person: receipts, deliveries, cancellations, emergencies, tickets, services about to end.

    Each count is the one the menu shows beside «مالی» (``nav_work_counts.count_queries``), so the two never disagree.
    """
    expire_days = max(1, min(30, int(expire_days or 3)))

    tickets_q = select(func.count()).select_from(Ticket).where(
        Ticket.status == "open", ticket_shop_clause(reseller_id)
    )
    work = await _money_work(session, reseller_id)
    tickets = int((await session.execute(tickets_q)).scalar() or 0)

    # Expiring: only scan services that could expire in-window (created within
    # max plan length), instead of loading the full service table.
    cutoff = datetime.now(timezone.utc) + timedelta(days=expire_days)
    now = datetime.now(timezone.utc)
    max_days = int(
        (
            await session.execute(
                select(func.coalesce(func.max(Plan.duration_days), 0)).select_from(Plan)
            )
        ).scalar()
        or 0
    )
    expiring = 0
    if max_days > 0:
        scan_since = now - timedelta(days=max_days)
        rows = (
            await session.execute(
                select(UserService.created_at, Plan.duration_days)
                .select_from(UserService)
                .join(Plan, Plan.id == UserService.plan_id)
                .where(
                    UserService.plan_id.is_not(None),
                    Plan.duration_days.is_not(None),
                    UserService.created_at.is_not(None),
                    UserService.created_at >= scan_since,
                    UserService.quota_synced_at.is_(None),
                    UserService.is_cancelled.is_(False),
                    shop_services_clause(reseller_id),
                )
            )
        ).all()
        for created, days in rows:
            if not created or not days:
                continue
            try:
                exp = created
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                exp = exp + timedelta(days=int(days))
            except (TypeError, ValueError, OverflowError):
                # A plan with an unusable duration is left out of the count, not the whole list.
                continue
            if now <= exp <= cutoff:
                expiring += 1

    synced_q = (
        select(func.count())
        .select_from(UserService)
        .where(
            UserService.quota_synced_at.is_not(None),
            UserService.quota_expire_at.is_not(None),
            UserService.quota_expire_at >= now,
            UserService.quota_expire_at <= cutoff,
            UserService.is_cancelled.is_(False),
            shop_services_clause(reseller_id),
        )
    )
    expiring += int((await session.execute(synced_q)).scalar() or 0)

    items = _money_work_entries(work)
    if tickets:
        items.append(
            {
                "key": "tickets",
                "title": f"{to_fa_digits(tickets)} تیکت باز",
                "detail": "پشتیبانی کاربران",
                "href": "/tickets",
                "tone": "warn",
            }
        )
    if expiring:
        from app.services.users_ops import users_list_href

        items.append(
            {
                "key": "expiring",
                "title": f"{to_fa_digits(expiring)} سرویس نزدیک انقضا",
                "detail": f"تا {to_fa_digits(expire_days)} روز آینده",
                "href": users_list_href(filter_key="expiring"),
                "tone": "neutral",
            }
        )

    shop_review = 0
    if reseller_id is None:
        from app.services.service_shop_review import count_services_under_review

        shop_review = await count_services_under_review(session)
        if shop_review:
            items.append(
                {
                    "key": "shop_review",
                    "title": f"{to_fa_digits(shop_review)} سرویس در انتظار تعیین فروشگاه",
                    "detail": "تا تعیین نشود برای هیچ فروشگاهی نمایش داده نمی‌شود",
                    "href": "/service-shop-review",
                    "tone": "warn",
                }
            )

    # Low volume: services still flagged by the alert scheduler (clears on renew).
    low_q = (
        select(func.count())
        .select_from(UserService)
        .where(
            UserService.notified_traffic.is_(True),
            UserService.is_cancelled.is_(False),
            shop_services_clause(reseller_id),
        )
    )
    low_volume = int((await session.execute(low_q)).scalar() or 0)
    if low_volume:
        from app.services.users_ops import users_list_href

        items.append(
            {
                "key": "low_volume",
                "title": f"{to_fa_digits(low_volume)} سرویس با حجم کم",
                "detail": "اعلان حجم فعال",
                "href": users_list_href(filter_key="low_volume"),
                "tone": "warn",
            }
        )

    return {
        "pending": work["pending"],
        "tickets": tickets,
        "failures": work["delivery"],
        "cancellations": work["cancellations"],
        "emergency": work["emergency"],
        "expiring": expiring,
        "low_volume": low_volume,
        "shop_review": shop_review,
        # Key must NOT be named ``items`` — Jinja ``ac.items`` resolves to dict.items().
        "entries": items,
        "has_items": bool(items),
    }
