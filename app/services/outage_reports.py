"""Outage reports: store a customer's report, group reports into incidents, count, resolve.

Scopes: a shop's incident counts its own customers; the platform's incident (``scope None``)
counts every shop's customers, because all shops sell from the one panel. A report updates both.

Concurrency: a customer's submissions run one at a time (row lock on the customer), so the
«already reported in this window» check and the insert cannot race. An incident is opened with
``INSERT .. ON CONFLICT`` on the one-open-per-scope-and-config index, the alert is raised with a
conditional ``UPDATE`` (``alert_status = 'none'``), and resolving claims each report with
``UPDATE .. WHERE closed_at IS NULL``. So repeating any step never alerts or notifies twice.
Incident rows are always touched in config order, so two submissions cannot deadlock.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from sqlalchemy import ColumnElement, and_, delete, distinct, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, OutageIncident, OutageReport
from app.services.customer_notice_queue import add_notice
from app.services.numbers import to_fa_digits
from app.services.outage_catalog import OPERATORS, PROVINCES, tag_label
from app.services.outage_settings import RESOLVED_ACTION, OutagePolicy, outage_policy
from app.services.staff_notice_card import NoticeCard, NoticeRow
from app.services.users import get_all_settings

logger = logging.getLogger(__name__)

STATUS_OPEN = "open"
STATUS_RESOLVED = "resolved"
STATUS_EXPIRED = "expired"
ALERT_NONE = "none"
ALERT_PENDING = "pending"
RETENTION = timedelta(days=30)
PURGE_BATCH = 1000
EXPIRE_BATCH = 200
BOARD_OPEN_LIMIT = 50
BOARD_CLOSED_LIMIT = 20
BOARD_CLOSED_AGE = timedelta(days=7)
BREAKDOWN_TOP = 3
# Reporters listed under each incident on the web page, newest first; the count shows the rest.
REPORTERS_SHOWN = 10
MAX_HOSTS_PER_REPORT = 40
NOT_OPEN = "این مورد دیگر باز نیست؛ صفحه را تازه کنید."
INVALID_CHOICE = "انتخاب‌ها معتبر نیستند؛ فرم را از اول پر کنید."
FEATURE_OFF = "گزارش قطعی در این ربات فعال نیست."


class OutageError(ValueError):
    """A rule the customer or staff member must see (Persian, safe to show)."""


@dataclass(frozen=True, slots=True)
class ReportDraft:
    """What the customer chose; ``hosts`` maps each panel host id to the name they saw."""

    hosts: dict[int, str]
    operators: tuple[str, ...]
    province: str
    is_bulk: bool = False


@dataclass(frozen=True, slots=True)
class SubmitResult:
    added: int
    repeated: int


class TagCount(NamedTuple):
    """An operator or province of an incident: catalog key (it picks the tag colour), label, customers."""

    key: str
    label: str
    count: int


@dataclass(slots=True)
class IncidentStats:
    customers: int = 0
    bulk_customers: int = 0
    operators: list[TagCount] = field(default_factory=list)
    provinces: list[TagCount] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class Reporter:
    """One customer who reported an incident: plain-text name, what they chose, their latest report."""

    name: str
    operators: tuple[TagCount, ...]
    provinces: tuple[TagCount, ...]
    reported_at: datetime


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _scope_clause(column: ColumnElement, scope: int | None) -> ColumnElement[bool]:
    return column.is_(None) if scope is None else column == int(scope)


async def scope_policy(session: AsyncSession, scope: int | None) -> OutagePolicy:
    """The settings of a shop, or of the platform bot when ``scope`` is ``None``."""
    return outage_policy(await get_all_settings(session, reseller_id=int(scope) if scope else 0))


def _check_draft(draft: ReportDraft, policy: OutagePolicy) -> None:
    allowed_operators = {choice.key for choice in policy.operators}
    allowed_provinces = {choice.key for choice in policy.provinces}
    if (
        not draft.hosts
        or len(draft.hosts) > MAX_HOSTS_PER_REPORT
        or not draft.operators
        or not set(draft.operators) <= allowed_operators
        or draft.province not in allowed_provinces
    ):
        raise OutageError(INVALID_CHOICE)


async def _touch_incident(
    session: AsyncSession, scope: int | None, host_id: int, host_name: str, now: datetime, window: timedelta
) -> int:
    """The open incident of this scope and config, refreshed; a stale one is closed and a new one opened."""
    await session.execute(
        update(OutageIncident)
        .where(
            _scope_clause(OutageIncident.reseller_id, scope),
            OutageIncident.pg_host_id == host_id,
            OutageIncident.status == STATUS_OPEN,
            OutageIncident.last_report_at < now - window,
        )
        .values(status=STATUS_EXPIRED)
    )
    stmt = pg_insert(OutageIncident).values(
        reseller_id=scope, pg_host_id=host_id, host_name=host_name, status=STATUS_OPEN,
        opened_at=now, last_report_at=now, alert_status=ALERT_NONE,
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[text("coalesce(reseller_id, 0)"), OutageIncident.pg_host_id],
        index_where=text("status = 'open'"),
        set_={"last_report_at": now, "host_name": host_name},
    ).returning(OutageIncident.id)
    return int((await session.execute(stmt)).scalar_one())


def _incident_reports() -> ColumnElement[bool]:
    """Reports that belong to an incident: same config, its scope, inside its open period."""
    return and_(
        OutageReport.pg_host_id == OutageIncident.pg_host_id,
        or_(OutageIncident.reseller_id.is_(None), OutageReport.reseller_id == OutageIncident.reseller_id),
        OutageReport.created_at >= OutageIncident.opened_at,
        OutageReport.created_at <= OutageIncident.last_report_at,
    )


async def _raise_alert_if_due(session: AsyncSession, incident_id: int, threshold: int) -> None:
    if threshold <= 0:
        return
    customers = (
        select(func.count(func.distinct(OutageReport.bot_user_id)))
        .where(_incident_reports())
        .correlate(OutageIncident)
        .scalar_subquery()
    )
    await session.execute(
        update(OutageIncident)
        .where(
            OutageIncident.id == incident_id,
            OutageIncident.status == STATUS_OPEN,
            OutageIncident.alert_status == ALERT_NONE,
            customers >= threshold,
        )
        .values(alert_status=ALERT_PENDING)
    )


async def submit_report(session: AsyncSession, *, user_id: int, shop_id: int | None, draft: ReportDraft) -> SubmitResult:
    """Store the report and update the shop's and the platform's incidents; commits."""
    policy = await scope_policy(session, shop_id)
    if not policy.enabled:
        raise OutageError(FEATURE_OFF)
    _check_draft(draft, policy)
    scopes: list[tuple[int | None, OutagePolicy]] = [(None, await scope_policy(session, None))]
    if shop_id is not None:
        scopes.insert(0, (int(shop_id), policy))
    now = _now()
    await session.execute(select(BotUser.id).where(BotUser.id == int(user_id)).with_for_update())
    recent = set(
        await session.scalars(
            select(OutageReport.pg_host_id).where(
                OutageReport.bot_user_id == int(user_id),
                OutageReport.pg_host_id.in_(list(draft.hosts)),
                OutageReport.created_at >= now - policy.window,
                OutageReport.closed_at.is_(None),
            )
        )
    )
    new_hosts = {host_id: draft.hosts[host_id] for host_id in sorted(draft.hosts) if host_id not in recent}
    for host_id, name in new_hosts.items():
        for operator in draft.operators:
            session.add(OutageReport(
                reseller_id=shop_id, bot_user_id=int(user_id), pg_host_id=host_id, host_name=name[:128],
                operator=operator, province=draft.province, is_bulk=draft.is_bulk, created_at=now,
            ))
    touched = [
        (await _touch_incident(session, scope, host_id, name[:128], now, scope_rules.window), scope_rules)
        for host_id, name in new_hosts.items()
        for scope, scope_rules in scopes
    ]
    await session.flush()
    for incident_id, scope_rules in touched:
        await _raise_alert_if_due(session, incident_id, scope_rules.alert_threshold)
    await session.commit()
    return SubmitResult(added=len(new_hosts), repeated=len(draft.hosts) - len(new_hosts))


def _top(rows: Iterable[tuple[int, str, int]], label: Callable[[str], str]) -> dict[int, list[TagCount]]:
    grouped: dict[int, list[TagCount]] = {}
    for incident_id, key, count in rows:
        grouped.setdefault(int(incident_id), []).append(TagCount(str(key), label(key), int(count)))
    return {key: sorted(items, key=lambda item: -item.count) for key, items in grouped.items()}


async def incident_stats_many(session: AsyncSession, incident_ids: Sequence[int]) -> dict[int, IncidentStats]:
    """Counts of distinct customers per incident, operator and province, in four queries."""
    ids = [int(i) for i in incident_ids]
    stats = {incident_id: IncidentStats() for incident_id in ids}
    if not ids:
        return stats
    joined = select(OutageIncident.id).join(OutageReport, _incident_reports()).where(OutageIncident.id.in_(ids))
    people = func.count(func.distinct(OutageReport.bot_user_id))
    for incident_id, total in await session.execute(joined.add_columns(people).group_by(OutageIncident.id)):
        stats[int(incident_id)].customers = int(total)
    bulk = joined.where(OutageReport.is_bulk.is_(True)).add_columns(people).group_by(OutageIncident.id)
    for incident_id, total in await session.execute(bulk):
        stats[int(incident_id)].bulk_customers = int(total)
    for column, attr, label in (
        (OutageReport.operator, "operators", tag_label),
        (OutageReport.province, "provinces", tag_label),
    ):
        rows = await session.execute(joined.add_columns(column, people).group_by(OutageIncident.id, column))
        for incident_id, items in _top(rows, label).items():
            setattr(stats[incident_id], attr, items)
    return stats


_OPERATOR_ORDER = {choice.key: index for index, choice in enumerate(OPERATORS)}
_PROVINCE_ORDER = {choice.key: index for index, choice in enumerate(PROVINCES)}


def reporter_name(full_name: str | None, username: str | None, telegram_id: int | None) -> str:
    """The name staff know the customer by: Telegram name, else @username, else the numeric id."""
    name = (full_name or "").strip()
    handle = (username or "").strip().lstrip("@")
    return name or (f"@{handle}" if handle else str(telegram_id or "—"))


def _tags(keys: Iterable[str] | None, order: dict[str, int]) -> tuple[TagCount, ...]:
    ordered = sorted({str(key) for key in keys or ()}, key=lambda key: order.get(key, len(order)))
    return tuple(TagCount(key, tag_label(key), 1) for key in ordered)


async def incident_reporters_many(session: AsyncSession, incident_ids: Sequence[int]) -> dict[int, list[Reporter]]:
    """The newest ``REPORTERS_SHOWN`` reporters of each incident, with their names, in one query."""
    ids = [int(i) for i in incident_ids]
    found: dict[int, list[Reporter]] = {incident_id: [] for incident_id in ids}
    if not ids:
        return found
    per_customer = (
        select(
            OutageIncident.id.label("incident_id"),
            OutageReport.bot_user_id.label("user_id"),
            func.max(OutageReport.created_at).label("last_at"),
            func.array_agg(distinct(OutageReport.operator)).label("operators"),
            func.array_agg(distinct(OutageReport.province)).label("provinces"),
        )
        .join(OutageReport, _incident_reports())
        .where(OutageIncident.id.in_(ids))
        .group_by(OutageIncident.id, OutageReport.bot_user_id)
        .subquery()
    )
    rank = func.row_number().over(partition_by=per_customer.c.incident_id, order_by=per_customer.c.last_at.desc())
    ranked = select(per_customer, rank.label("rank")).subquery()
    rows = await session.execute(
        select(
            ranked.c.incident_id, ranked.c.last_at, ranked.c.operators, ranked.c.provinces,
            BotUser.full_name, BotUser.username, BotUser.telegram_id,
        )
        .join(BotUser, BotUser.id == ranked.c.user_id)
        .where(ranked.c.rank <= REPORTERS_SHOWN)
        .order_by(ranked.c.incident_id, ranked.c.last_at.desc())
    )
    for incident_id, last_at, operators, provinces, full_name, username, telegram_id in rows:
        found[int(incident_id)].append(Reporter(
            name=reporter_name(full_name, username, telegram_id),
            operators=_tags(operators, _OPERATOR_ORDER),
            provinces=_tags(provinces, _PROVINCE_ORDER),
            reported_at=last_at,
        ))
    return found


async def incident_for_scope(session: AsyncSession, incident_id: int, scope: int | None) -> OutageIncident | None:
    """The incident when it belongs to ``scope``; ``None`` for another shop's id."""
    return await session.scalar(
        select(OutageIncident).where(
            OutageIncident.id == int(incident_id), _scope_clause(OutageIncident.reseller_id, scope)
        )
    )


@dataclass(frozen=True, slots=True)
class ResolveResult:
    host_name: str
    notified: int


async def _close_reports(session: AsyncSession, incident: OutageIncident, now: datetime) -> set[tuple[int, int | None]]:
    """Claim the incident's open reports; (customer, shop) pairs claimed by this call only."""
    conditions = [
        OutageReport.pg_host_id == incident.pg_host_id,
        OutageReport.created_at >= incident.opened_at,
        # Reports after the incident's last one belong to a newer incident on the same config.
        OutageReport.created_at <= incident.last_report_at,
        OutageReport.closed_at.is_(None),
    ]
    if incident.reseller_id is not None:
        # A shop closes only its own customers' reports; the platform's incident covers every shop.
        conditions.append(OutageReport.reseller_id == int(incident.reseller_id))
    claimed = await session.execute(
        update(OutageReport).where(*conditions).values(closed_at=now)
        .returning(OutageReport.bot_user_id, OutageReport.reseller_id)
    )
    return {(int(user_id), shop) for user_id, shop in claimed}


async def _queue_fixed_notices(session: AsyncSession, incident: OutageIncident, pairs: set[tuple[int, int | None]]) -> int:
    """One «fixed» message per customer and shop, only where that shop's setting allows it."""
    shops = {shop for _user_id, shop in pairs}
    telling = {shop for shop in shops if (await scope_policy(session, shop)).notify_reporters}
    pairs = {pair for pair in pairs if pair[1] in telling}
    if not pairs:
        return 0
    users = dict(
        (await session.execute(
            select(BotUser.id, BotUser.telegram_id).where(BotUser.id.in_({uid for uid, _shop in pairs}))
        )).all()
    )
    queued = 0
    for user_id, shop in sorted(pairs, key=lambda pair: (pair[0], pair[1] or 0)):
        if users.get(user_id):
            add_notice(
                session, shop_id=shop, bot_user_id=user_id, telegram_id=int(users[user_id]),
                action=RESOLVED_ACTION, service_name=incident.host_name, reason="",
            )
            queued += 1
    return queued


async def resolve_incident(session: AsyncSession, incident_id: int, *, scope: int | None) -> ResolveResult:
    """Mark the incident fixed, close its reports and tell reporters whose shop allows it; commits.

    The platform's resolution also closes every shop's open incident on the same config.
    """
    now = _now()
    incident = await session.scalar(
        update(OutageIncident)
        .where(
            OutageIncident.id == int(incident_id),
            _scope_clause(OutageIncident.reseller_id, scope),
            OutageIncident.status.in_((STATUS_OPEN, STATUS_EXPIRED)),
        )
        .values(status=STATUS_RESOLVED, resolved_at=now)
        .returning(OutageIncident)
    )
    if incident is None:
        raise OutageError(NOT_OPEN)
    if scope is None:
        await session.execute(
            update(OutageIncident)
            .where(
                OutageIncident.pg_host_id == incident.pg_host_id,
                OutageIncident.reseller_id.is_not(None),
                OutageIncident.status == STATUS_OPEN,
                # A shop incident opened after this one's last report is a newer outage.
                OutageIncident.opened_at <= incident.last_report_at,
            )
            .values(status=STATUS_RESOLVED, resolved_at=now)
        )
    pairs = await _close_reports(session, incident, now)
    notified = await _queue_fixed_notices(session, incident, pairs) if pairs else 0
    await session.commit()
    return ResolveResult(host_name=incident.host_name, notified=notified)


@dataclass(frozen=True, slots=True)
class BoardRow:
    incident: OutageIncident
    stats: IncidentStats
    is_quiet: bool
    reporters: list[Reporter] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class IncidentBoard:
    active: list[BoardRow]
    closed: list[BoardRow]
    policy: OutagePolicy


async def count_open_incidents(session: AsyncSession, scope: int | None) -> int:
    """Open incidents of ``scope``, also those still under the alert threshold."""
    total = await session.scalar(
        select(func.count())
        .select_from(OutageIncident)
        .where(_scope_clause(OutageIncident.reseller_id, scope), OutageIncident.status == STATUS_OPEN)
    )
    return int(total or 0)


async def incident_board(session: AsyncSession, scope: int | None) -> IncidentBoard:
    """Open incidents (newest report first) and those closed in the last week, with their counts."""
    policy = await scope_policy(session, scope)
    now = _now()
    in_scope = _scope_clause(OutageIncident.reseller_id, scope)
    active = list(await session.scalars(
        select(OutageIncident).where(in_scope, OutageIncident.status == STATUS_OPEN)
        .order_by(OutageIncident.last_report_at.desc()).limit(BOARD_OPEN_LIMIT)
    ))
    closed = list(await session.scalars(
        select(OutageIncident).where(
            in_scope, OutageIncident.status != STATUS_OPEN, OutageIncident.last_report_at >= now - BOARD_CLOSED_AGE
        ).order_by(OutageIncident.last_report_at.desc()).limit(BOARD_CLOSED_LIMIT)
    ))
    ids = [row.id for row in (*active, *closed)]
    stats = await incident_stats_many(session, ids)
    reporters = await incident_reporters_many(session, ids)
    quiet_before = now - policy.window
    return IncidentBoard(
        active=[BoardRow(row, stats[row.id], row.last_report_at < quiet_before, reporters[row.id]) for row in active],
        closed=[BoardRow(row, stats[row.id], False, reporters[row.id]) for row in closed],
        policy=policy,
    )


def _breakdown(items: list[TagCount]) -> str:
    """The top labels with their counts, as plain text."""
    shown = " · ".join(f"{item.label} {to_fa_digits(item.count)}" for item in items[:BREAKDOWN_TOP])
    rest = len(items) - BREAKDOWN_TOP
    return shown + (f" · و {to_fa_digits(rest)} مورد دیگر" if rest > 0 else "")


def incident_alert_card(incident: OutageIncident, stats: IncidentStats, *, window_minutes: int) -> NoticeCard:
    """The staff alert: config (copyable), customers, status, top operators and provinces."""
    status = {STATUS_RESOLVED: "✅ رفع شد", STATUS_EXPIRED: "⏸ گزارش تازه‌ای نیامد"}.get(incident.status, "🔴 باز")
    rows = [
        NoticeRow("🔌", "کانفیگ", incident.host_name or str(incident.pg_host_id), code=True),
        NoticeRow("👥", "گزارش‌دهنده‌ها", f"{to_fa_digits(stats.customers)} مشتری"),
        NoticeRow("📌", "وضعیت", status),
    ]
    if stats.operators:
        rows.append(NoticeRow("📶", "اپراتور", _breakdown(stats.operators), verbatim=True))
    if stats.provinces:
        rows.append(NoticeRow("📍", "استان", _breakdown(stats.provinces), verbatim=True))
    if stats.bulk_customers:
        rows.append(NoticeRow("🧺", "«همهٔ کانفیگ‌ها»", f"{to_fa_digits(stats.bulk_customers)} نفر"))
    note = f"⏱ گزارش‌ها تا {to_fa_digits(window_minutes)} دقیقه بعد از آخرین گزارش شمرده می‌شوند."
    return NoticeCard("🚨 گزارش قطعی", rows, notes=[note])


def incident_alert_text(incident: OutageIncident, stats: IncidentStats, *, window_minutes: int) -> str:
    """The alert as Telegram HTML, for a client that refuses rich messages; values are escaped."""
    return incident_alert_card(incident, stats, window_minutes=window_minutes).text()


async def expire_quiet_incidents(session: AsyncSession) -> int:
    """Close open incidents that had no report within their scope's window; commits. Bounded per call."""
    now = _now()
    rows = (await session.execute(
        select(OutageIncident.id, OutageIncident.reseller_id, OutageIncident.last_report_at)
        .where(OutageIncident.status == STATUS_OPEN, OutageIncident.last_report_at < now - timedelta(minutes=10))
        .order_by(OutageIncident.last_report_at).limit(EXPIRE_BATCH)
    )).all()
    windows: dict[int | None, timedelta] = {}
    quiet: list[int] = []
    for incident_id, scope, last_report_at in rows:
        if scope not in windows:
            windows[scope] = (await scope_policy(session, scope)).window
        if last_report_at < now - windows[scope]:
            quiet.append(int(incident_id))
    if quiet:
        await session.execute(
            update(OutageIncident)
            .where(OutageIncident.id.in_(quiet), OutageIncident.status == STATUS_OPEN)
            .values(status=STATUS_EXPIRED)
        )
    await session.commit()
    return len(quiet)


async def purge_old_reports(session: AsyncSession) -> int:
    """Delete reports and closed incidents older than the retention period; commits. Bounded per call."""
    cutoff = _now() - RETENTION
    old_reports = select(OutageReport.id).where(OutageReport.created_at < cutoff).limit(PURGE_BATCH)
    removed = (await session.execute(delete(OutageReport).where(OutageReport.id.in_(old_reports)))).rowcount or 0
    old_incidents = (
        select(OutageIncident.id)
        .where(OutageIncident.status != STATUS_OPEN, OutageIncident.last_report_at < cutoff)
        .limit(PURGE_BATCH)
    )
    await session.execute(delete(OutageIncident).where(OutageIncident.id.in_(old_incidents)))
    await session.commit()
    return int(removed)
