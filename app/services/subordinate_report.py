"""Periodic subordinate (child reseller) digest for Owner and Level-1 parents.

Security:
- Children are resolved only from ``org_principals`` parent/depth edges.
- Metrics always use the child's ``ResellerProfile.user_id`` as ``reseller_id``.
- Level-2 actors have no children → empty report / skip send.
- Never trusts client-supplied parent/reseller ids.
"""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import datetime

from aiogram.types import InputRichMessage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, OrgPrincipal, ResellerProfile, UserService
from app.services.daily_report import previous_day_activity
from app.services.finance_reports import shop_ops_snapshot
from app.services.formatting import format_toman
from app.services.pasarguard import get_pg
from app.services.pg_overview import admin_usage_snapshot
from app.services.rich_report import RichGrid, RichSection, build_rich_report
from app.services.service_scope import shop_services_clause
from app.services.org_principals import (
    DEPTH_ONE,
    DEPTH_TWO,
    STATUS_ACTIVE,
    ensure_owner_principal,
    is_owner_principal,
)

log = logging.getLogger(__name__)

SETTING_ENABLED = "subordinate_report_enabled"
SETTING_LAST = "subordinate_report_last"
PERIOD_LABEL = "روز گذشته"
TOTAL_LABEL = "جمع"
INACTIVE_MARK = "(غیرفعال)"


@dataclass(frozen=True)
class SubordinateShop:
    principal_id: int
    reseller_profile_id: int
    reseller_user_id: int
    display_name: str
    is_active: bool


@dataclass(frozen=True)
class SubordinateStats:
    shop: SubordinateShop
    users_new: int
    users_total: int
    orders_new: int
    orders_delivered: int
    revenue_today: int
    services_total: int
    traffic_text: str


async def list_direct_subordinate_shops(
    session: AsyncSession,
    *,
    parent: OrgPrincipal,
) -> list[SubordinateShop]:
    """Direct shop children only: Owner→L1, L1→L2. L2→[]."""
    if parent is None:
        return []
    if is_owner_principal(parent):
        child_depth = DEPTH_ONE
    elif int(parent.depth) == DEPTH_ONE and str(parent.status) == STATUS_ACTIVE:
        child_depth = DEPTH_TWO
    else:
        return []

    result = await session.execute(
        select(OrgPrincipal, ResellerProfile, BotUser)
        .join(
            ResellerProfile,
            ResellerProfile.id == OrgPrincipal.reseller_profile_id,
        )
        .join(BotUser, BotUser.id == ResellerProfile.user_id)
        .where(
            OrgPrincipal.parent_id == int(parent.id),
            OrgPrincipal.depth == int(child_depth),
            OrgPrincipal.reseller_profile_id.is_not(None),
        )
        .order_by(OrgPrincipal.id.asc())
    )
    out: list[SubordinateShop] = []
    for principal, profile, user in result.all():
        name = (
            (user.full_name or "").strip()
            or (user.username or "").strip()
            or (profile.bot_username or "").strip()
            or (profile.web_username or "").strip()
            or f"#{int(user.id)}"
        )
        out.append(
            SubordinateShop(
                principal_id=int(principal.id),
                reseller_profile_id=int(profile.id),
                reseller_user_id=int(profile.user_id),
                display_name=name,
                is_active=bool(profile.is_active)
                and str(principal.status) == STATUS_ACTIVE,
            )
        )
    return out


async def collect_subordinate_stats(
    session: AsyncSession,
    shops: list[SubordinateShop],
    *,
    traffic_by_user_id: dict[int, str] | None = None,
    now: datetime | None = None,
) -> list[SubordinateStats]:
    """Per-child shop stats for the previous full Tehran day, the same day the daily report covers.

    The digest is sent in the early hours, so «today» would hold only a few hours of activity.
    Traffic text is optional/best-effort. The parent has few direct children, so the per-child
    aggregate queries stay bounded.
    """
    traffic_by_user_id = traffic_by_user_id or {}
    out: list[SubordinateStats] = []
    for shop in shops:
        rid = int(shop.reseller_user_id)
        day = await previous_day_activity(session, reseller_id=rid, now=now)
        ops = await shop_ops_snapshot(session, reseller_id=rid)
        svc_total = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(UserService)
                    .join(BotUser, BotUser.id == UserService.bot_user_id)
                    .where(shop_services_clause(rid), BotUser.is_demo.is_(False))
                )
            ).scalar()
            or 0
        )
        out.append(
            SubordinateStats(
                shop=shop,
                users_new=int(day.get("users_new") or 0),
                users_total=int(ops.get("total_users") or 0),
                orders_new=int(day.get("orders_new") or 0),
                orders_delivered=int(day.get("orders_delivered") or 0),
                revenue_today=int(day.get("revenue_today") or 0),
                services_total=svc_total,
                traffic_text=(traffic_by_user_id.get(rid) or "—"),
            )
        )
    return out


def format_subordinate_report(
    rows: list[SubordinateStats],
    *,
    title: str = "گزارش نمایندگان",
    period_label: str = PERIOD_LABEL,
) -> str:
    """Telegram HTML digest — one block per direct child."""
    lines = [
        f"📋 <b>{html.escape(title)}</b>",
        f"📅 دوره: {html.escape(period_label)}",
        "",
    ]
    if not rows:
        lines.append("زیرمجموعه‌ای برای گزارش نیست.")
        return "\n".join(lines)

    for i, row in enumerate(rows, start=1):
        name = html.escape(row.shop.display_name)
        status = "" if row.shop.is_active else " <i>(غیرفعال)</i>"
        lines.append(f"<b>{i}) {name}</b>{status}")
        lines.append(f"• کاربران جدید: {row.users_new}")
        lines.append(f"• کل کاربران: {row.users_total}")
        lines.append(f"• سفارش / خرید: {row.orders_new}")
        lines.append(f"• فروش (تحویل): {row.orders_delivered}")
        lines.append(f"• مبلغ فروش: {html.escape(format_toman(row.revenue_today))}")
        lines.append(f"• سرویس‌ها: {row.services_total}")
        lines.append(f"• حجم: <code>{html.escape(row.traffic_text)}</code>")
        lines.append("")
    return "\n".join(lines).rstrip()


@dataclass(frozen=True, slots=True)
class SubordinateDigest:
    """The digest as Telegram HTML text and as the rich layout sent first."""

    text: str
    rich: InputRichMessage


def subordinate_report_rich(
    rows: list[SubordinateStats], *, title: str, period_label: str = PERIOD_LABEL
) -> InputRichMessage:
    """Two grids: the report day's activity with a total row, then each shop's running totals."""
    activity = [
        [_shop_label(r), str(r.users_new), str(r.orders_new), str(r.orders_delivered), format_toman(r.revenue_today)]
        for r in rows
    ]
    activity.append([
        TOTAL_LABEL,
        str(sum(r.users_new for r in rows)),
        str(sum(r.orders_new for r in rows)),
        str(sum(r.orders_delivered for r in rows)),
        format_toman(sum(r.revenue_today for r in rows)),
    ])
    totals = [[_shop_label(r), str(r.users_total), str(r.services_total), r.traffic_text] for r in rows]
    sections = [
        RichSection(text=f"📅 دوره: {period_label}"),
        RichSection(
            heading=f"📊 فعالیت {period_label}",
            grid=RichGrid(header=["نماینده", "کاربر جدید", "سفارش", "فروش", "مبلغ"], rows=activity),
        ),
        RichSection(
            heading="📈 آمار کل",
            grid=RichGrid(header=["نماینده", "کل کاربران", "سرویس‌ها", "حجم"], rows=totals),
        ),
    ]
    return build_rich_report(f"📋 {title}", sections)


def _shop_label(row: SubordinateStats) -> str:
    return row.shop.display_name if row.shop.is_active else f"{row.shop.display_name} {INACTIVE_MARK}"


async def build_subordinate_report_for_parent(
    session: AsyncSession,
    *,
    parent: OrgPrincipal,
    traffic_by_user_id: dict[int, str] | None = None,
    now: datetime | None = None,
) -> SubordinateDigest | None:
    """The digest of the parent's direct children, or ``None`` when it has none to report."""
    shops = await list_direct_subordinate_shops(session, parent=parent)
    if not shops:
        return None
    stats = await collect_subordinate_stats(
        session, shops, traffic_by_user_id=traffic_by_user_id, now=now
    )
    title = (
        "گزارش نمایندگان"
        if is_owner_principal(parent)
        else "گزارش زیرنمایندگان"
    )
    return SubordinateDigest(
        text=format_subordinate_report(stats, title=title),
        rich=subordinate_report_rich(stats, title=title),
    )


def _role_index(roles: object) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for role in roles if isinstance(roles, list) else []:
        if isinstance(role, dict) and str(role.get("id") or "").isdigit():
            out[int(role["id"])] = role
    return out


async def subordinate_traffic_map(session: AsyncSession, shops: list[SubordinateShop]) -> dict[int, str]:
    """Shop user id -> the panel traffic label of its admin; best effort, never fails the digest.

    Two panel reads for the whole digest (admins and roles), whatever the number of shops.
    """
    if not shops:
        return {}
    try:
        pg = get_pg()
        admins = await pg.get_admins()
        roles = _role_index(await pg.get_admin_roles())
    except Exception:  # noqa: BLE001 - the panel being down only blanks the traffic column
        log.debug("subordinate report traffic skipped", exc_info=True)
        return {}
    by_username = {
        str(a.get("username") or "").strip().lower(): a for a in admins or [] if isinstance(a, dict) and a.get("username")
    }
    profiles = await session.scalars(
        select(ResellerProfile).where(ResellerProfile.id.in_([s.reseller_profile_id for s in shops]))
    )
    out: dict[int, str] = {}
    for profile in profiles:
        admin = by_username.get((profile.pg_admin_username or "").strip().lower())
        if admin is None:
            continue
        role_id = admin.get("role_id")
        role = roles.get(int(role_id)) if str(role_id or "").isdigit() else None
        out[int(profile.user_id)] = str(admin_usage_snapshot(admin, role).get("traffic_text") or "—")
    return out


async def load_owner_parent(session: AsyncSession) -> OrgPrincipal | None:
    try:
        return await ensure_owner_principal(session)
    except Exception:
        log.debug("subordinate report: owner principal unavailable", exc_info=True)
        return None
