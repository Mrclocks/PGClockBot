"""Compare a restored database with the panel and list what only the owner can decide.

Nothing here changes anything. A difference with one safe answer is not a question: a panel limit above
the recorded one is already read as added by hand and kept until the next renewal (``hand_added``).
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Order,
    OrderStatus,
    PgAdminSubscription,
    ResellerProfile,
    ServiceEmergency,
    ServiceFreeze,
    ServiceReservation,
    UserService,
)
from app.services.formatting import parse_expire
from app.services.panel_match import PanelUnreadable, match_panel
from app.services.pg_read_cache import uncached_reads
from app.services.plan_links import find_broken_links

MISSING, ENDED, OPEN_WORK, OTHER_PANEL, PLANS = "missing", "ended", "work", "panel", "plans"
WORK_LIMIT = 2000
NAMES_SHOWN = 8
GATE_CONCURRENCY = 5
# The panel rounds and shifts expiry times a little; a real renewal moves them by days.
EXPIRY_TOLERANCE = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class Question:
    """One difference the owner decides. ``name`` is the representative, or empty for the other kinds."""

    kind: str
    name: str
    services: int = 0
    # Of ``services`` that were looked up, how many the panel knows (only for another panel).
    found: int = 0
    # Deleted in the bot after the backup was made, as far as the live database could tell.
    was_deleted: bool = False
    rows: tuple[tuple[Any, ...], ...] = ()
    # Of ``rows``, how many can be linked again by name (only for plans).
    fixable: int = 0
    shown: str = ""

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.name}"

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "key": self.key}


async def _admins_by_name(pg: Any) -> dict[str, dict[str, Any]]:
    try:
        with uncached_reads():
            admins = await pg.get_admins()
    except Exception as exc:
        raise PanelUnreadable from exc
    return {str(admin.get("username") or "").lower(): admin for admin in admins}


async def _really_missing(pg: Any, names: Sequence[str]) -> set[str]:
    """The names every lookup denies: an account that may not list admins must not look like a deletion."""
    turn = asyncio.Semaphore(GATE_CONCURRENCY)

    async def gate(name: str) -> str:
        async with turn:
            return (await pg.get_admin_gate(name))[0]

    answers = await asyncio.gather(*(gate(name) for name in names))
    if any(answer not in {"ok", "missing"} for answer in answers):
        raise PanelUnreadable
    return {name for name, answer in zip(names, answers, strict=True) if answer == "missing"}


async def _representatives(session: AsyncSession) -> dict[str, int]:
    """Panel admin of every representative and how many services its shop has."""
    rows = await session.execute(
        select(ResellerProfile.pg_admin_username, func.count(UserService.id))
        .outerjoin(UserService, UserService.shop_id == ResellerProfile.user_id)
        .where(ResellerProfile.pg_admin_username.is_not(None), ResellerProfile.pg_admin_username != "")
        .group_by(ResellerProfile.pg_admin_username)
    )
    return {str(name): int(count) for name, count in rows}


def _seems_ended(sub: PgAdminSubscription, now: datetime) -> bool:
    if sub.access_status == "expired":
        return not sub.access_pending
    return sub.access_status == "active" and sub.expires_at is not None and sub.expires_at <= now


async def _ended_but_running(
    session: AsyncSession, admins: Mapping[str, Mapping[str, Any]], known: Collection[str], now: datetime
) -> list[str]:
    """Representatives whose recorded period is over while the panel serves them: renewed after the backup."""
    subs = (await session.scalars(
        select(PgAdminSubscription)
        .where(or_(PgAdminSubscription.access_status == "expired", PgAdminSubscription.expires_at <= now))
        .order_by(PgAdminSubscription.id)
    )).all()
    return [
        sub.pg_username for sub in subs
        if sub.pg_username not in known and _seems_ended(sub, now)
        and str((admins.get(sub.pg_username.lower()) or {}).get("status") or "") == "active"
    ]


def _open_work() -> list[tuple[str, Any, Select[Any]]]:
    waiting = (OrderStatus.PAID.value, OrderStatus.DELIVERING.value, OrderStatus.AWAITING_APPROVAL.value)
    return [
        ("orders", Order, select(Order.id, Order.service_id).where(Order.status.in_(waiting))),
        ("service_reservations", ServiceReservation, select(ServiceReservation.id, ServiceReservation.service_id)
         .where(ServiceReservation.status.in_(("reserved", "activating")))),
        ("service_freezes", ServiceFreeze, select(ServiceFreeze.id, ServiceFreeze.service_id)
         .where(ServiceFreeze.status.in_(("frozen", "resuming")))),
        ("service_emergencies", ServiceEmergency, select(ServiceEmergency.id, ServiceEmergency.service_id)
         .where(ServiceEmergency.status.in_(("pending", "applying")))),
    ]


def _changed_since(service: UserService, user: Mapping[str, Any]) -> bool:
    """The panel gives another volume or end date than the backup last saw."""
    if service.quota_synced_at is None:
        return False
    if int(user.get("data_limit") or 0) != int(service.quota_data_limit_bytes or 0):
        return True
    ends, seen = parse_expire(user.get("expire")), service.quota_expire_at
    if ends is None or seen is None:
        return ends is not seen
    return abs(ends - seen) > EXPIRY_TOLERANCE


async def _panel_rows(pg: Any, services: Sequence[UserService]) -> dict[int, dict[str, Any]]:
    from app.services.panel_ownership import users_on_panel  # imports the panel client, which reads the settings

    wanted = {int(s.pg_user_id): str(s.pg_username or "").strip().lower() for s in services if s.pg_user_id}
    try:
        return {int(row["id"]): row for row in await users_on_panel(pg, wanted)}
    except Exception as exc:
        raise PanelUnreadable from exc


async def _work_question(session: AsyncSession, pg: Any) -> list[Question]:
    """Open rows whose work the panel seems to have already; asked only when the live database was lost."""
    found: list[tuple[str, int, int | None]] = []
    for table, model, query in _open_work():
        rows = await session.execute(query.order_by(model.id.desc()).limit(WORK_LIMIT))
        found += [(table, int(row_id), service_id) for row_id, service_id in rows]
    service_ids = {service_id for _table, _id, service_id in found if service_id}
    services = {s.id: s for s in await session.scalars(select(UserService).where(UserService.id.in_(service_ids)))}
    users = await _panel_rows(pg, list(services.values())) if services else {}
    done, names = [], []
    for table, row_id, service_id in found:
        service = services.get(service_id)
        user = users.get(int(service.pg_user_id or 0)) if service is not None else None
        if user is None:
            continue
        is_done = user.get("status") == "active" if table == "service_freezes" else _changed_since(service, user)
        if is_done:
            done.append((table, row_id))
            names.append(service.pg_username)
    if not done:
        return []
    return [Question(OPEN_WORK, "", rows=tuple(done), shown="، ".join(dict.fromkeys(names[:NAMES_SHOWN])))]


async def _plans_question(session: AsyncSession, pg: Any, *, check_names: bool) -> list[Question]:
    """Without a service that proves the panel, a group id counts only together with its name."""
    broken = await find_broken_links(session, pg, check_names=check_names)
    if not broken.rows:
        return []
    names = list(dict.fromkeys(broken.names))
    shown = "، ".join(names[:NAMES_SHOWN]) + (" …" if len(names) > NAMES_SHOWN else "")
    return [Question(PLANS, "", rows=tuple(broken.rows), fixable=broken.fixable, shown=shown)]


async def compare(
    session: AsyncSession, pg: Any, facts: Mapping[str, Any] | None, *, is_panel_accepted: bool = False
) -> list[Question]:
    """What the owner must decide; ``PanelUnreadable`` while the panel does not answer.

    On another panel nothing else is asked: every representative would look deleted, and rebuilding them
    there would write to the wrong panel.
    """
    is_proven_panel = False
    if not is_panel_accepted:
        match = await match_panel(session, pg)
        if match.is_other_panel:
            return [Question(OTHER_PANEL, "", services=match.checked, found=match.found)]
        is_proven_panel = match.found > 0
    # First, so the owner links the plans before anything is sold again.
    questions = await _plans_question(session, pg, check_names=not is_proven_panel)
    shops = await _representatives(session)
    known = dict((facts or {}).get("periods") or {})
    live_names = {str(name).lower() for name in (facts or {}).get("representatives") or []}
    if shops:
        admins = await _admins_by_name(pg)
        gone = await _really_missing(pg, [name for name in shops if name.lower() not in admins])
        questions += [
            Question(MISSING, name, services=shops[name], was_deleted=facts is not None and name.lower() not in live_names)
            for name in sorted(gone)
        ]
        ended = await _ended_but_running(session, admins, known, datetime.now(timezone.utc))
        questions += [Question(ENDED, name, services=shops.get(name, 0)) for name in ended]
    if not facts:
        questions += await _work_question(session, pg)
    return questions
