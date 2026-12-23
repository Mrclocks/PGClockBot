"""Prepared changes: stored when the assistant suggests one, applied once by the person it was shown to.

The model has no way to confirm. A tap claims the row with one conditional update before anything runs, so
a double tap, a second tab or a retry finds it taken. A row whose outcome could not be confirmed says so and
is never run again.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import AssistantAction
from app.py_compat import StrEnum
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_changes import Change, apply_change
from app.services.assistant_queries import ToolScope

logger = logging.getLogger(__name__)

# Long enough to read and decide, short enough that the shop has not moved on.
CONFIRM_WITHIN = timedelta(minutes=30)
# A row still running after this lost its process; what it did is not known.
RUNNING_AT_MOST = timedelta(minutes=5)
KEEP_FOR = timedelta(days=90)
TITLE_MAX = 255

NOT_FOUND = "این پیشنهاد پیدا نشد."
ALREADY_DECIDED = "تکلیف این پیشنهاد قبلاً روشن شده است."
EXPIRED = "مهلت تأیید تمام شده است؛ دوباره بخواهید."
CANCELLED = "انجام نشد؛ لغو کردید."
UNKNOWN = "نتیجه معلوم نیست و شاید انجام شده باشد؛ دوباره نفرستید و اول وضعیتش را ببینید."


class ActionStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    UNKNOWN = "unknown"
    CANCELLED = "cancelled"
    # Never stored: a pending row past ``CONFIRM_WITHIN``.
    EXPIRED = "expired"


STATUS_LABELS: dict[ActionStatus, str] = {
    ActionStatus.PENDING: "منتظر تأیید", ActionStatus.RUNNING: "در حال انجام", ActionStatus.DONE: "انجام شد",
    ActionStatus.FAILED: "انجام نشد", ActionStatus.UNKNOWN: "نتیجه نامعلوم", ActionStatus.CANCELLED: "لغو شد",
    ActionStatus.EXPIRED: "مهلت تمام شد",
}


@dataclass(frozen=True, slots=True)
class Asker:
    """The person a change was prepared for; nobody else can see or confirm it."""

    actor_key: str
    scope: ToolScope


def _mine(asker: Asker) -> tuple[ColumnElement[bool], ...]:
    shop_id = asker.scope.shop_id
    return (
        AssistantAction.actor_key == asker.actor_key,
        AssistantAction.shop_id.is_(None) if shop_id is None else AssistantAction.shop_id == int(shop_id),
    )


def _status(row: AssistantAction, now: datetime) -> ActionStatus:
    status = ActionStatus(row.status)
    if status is ActionStatus.PENDING and row.created_at < now - CONFIRM_WITHIN:
        return ActionStatus.EXPIRED
    if status is ActionStatus.RUNNING and row.decided_at is not None and row.decided_at < now - RUNNING_AT_MOST:
        return ActionStatus.UNKNOWN
    return status


def action_card(row: AssistantAction, now: datetime | None = None) -> Card:
    status = _status(row, now or datetime.now(timezone.utc))
    details = row.result or (UNKNOWN if status is ActionStatus.UNKNOWN else row.details)
    return Card(CardKind.ACTION, row.title, details, STATUS_LABELS[status], int(row.id), status.value)


async def save_change(session: AsyncSession, asker: Asker, change: Change) -> Card:
    """Store a prepared change; the same one still waiting is shown again instead of twice."""
    now = datetime.now(timezone.utc)
    arguments = json.dumps(change.arguments, ensure_ascii=False, sort_keys=True)
    row = await session.scalar(
        select(AssistantAction).where(
            *_mine(asker), AssistantAction.status == ActionStatus.PENDING.value, AssistantAction.kind == change.kind.value,
            AssistantAction.arguments == arguments, AssistantAction.created_at >= now - CONFIRM_WITHIN,
        ).order_by(AssistantAction.id.desc()).limit(1)
    )
    if row is None:
        await session.execute(delete(AssistantAction).where(AssistantAction.created_at < now - KEEP_FOR))
        row = AssistantAction(
            shop_id=asker.scope.shop_id, actor_key=asker.actor_key, kind=change.kind.value, arguments=arguments,
            title=change.title[:TITLE_MAX], details=change.details, status=ActionStatus.PENDING.value, created_at=now,
        )
        session.add(row)
        await session.commit()
    return action_card(row, now)


async def current_cards(session: AsyncSession, asker: Asker, cards: Iterable[Card]) -> tuple[Card, ...]:
    """``cards`` with every prepared change in the state it has now; other cards stay as they are."""
    kept = tuple(cards)
    ids = [card.entity_id for card in kept if card.kind is CardKind.ACTION]
    if not ids:
        return kept
    rows = await session.scalars(select(AssistantAction).where(*_mine(asker), AssistantAction.id.in_(ids)))
    now = datetime.now(timezone.utc)
    fresh = {int(row.id): action_card(row, now) for row in rows}
    gone = {"badge": STATUS_LABELS[ActionStatus.EXPIRED], "target": ActionStatus.EXPIRED.value}
    return tuple(
        card if card.kind is not CardKind.ACTION else fresh.get(card.entity_id) or replace(card, **gone) for card in kept
    )


async def change_card(session: AsyncSession, asker: Asker, action_id: int) -> Card | None:
    """One of this person's prepared changes as it is now; None when they have no such change."""
    row = await session.scalar(select(AssistantAction).where(*_mine(asker), AssistantAction.id == action_id))
    return action_card(row) if row else None


async def _load(session: AsyncSession, asker: Asker, action_id: int) -> AssistantAction:
    row = await session.scalar(select(AssistantAction).where(*_mine(asker), AssistantAction.id == action_id))
    if row is None:
        raise ValueError(NOT_FOUND)
    return row


async def _claim(session: AsyncSession, asker: Asker, action_id: int, status: ActionStatus) -> AssistantAction:
    """Move the row out of ``pending`` exactly once; raises ``ValueError`` when it is not waiting any more."""
    now = datetime.now(timezone.utc)
    claimed = await session.execute(
        update(AssistantAction).where(
            *_mine(asker), AssistantAction.id == action_id, AssistantAction.status == ActionStatus.PENDING.value,
            AssistantAction.created_at >= now - CONFIRM_WITHIN,
        ).values(status=status.value, decided_at=now, result=CANCELLED if status is ActionStatus.CANCELLED else "")
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    row = await _load(session, asker, action_id)
    if claimed.rowcount != 1:
        raise ValueError(EXPIRED if _status(row, now) is ActionStatus.EXPIRED else ALREADY_DECIDED)
    return row


async def _run(sessions: async_sessionmaker[AsyncSession], asker: Asker, row: AssistantAction) -> tuple[ActionStatus, str]:
    try:
        async with sessions() as session:
            text = await apply_change(
                session, asker.scope, kind=row.kind, arguments=json.loads(row.arguments), action_id=int(row.id)
            )
        return ActionStatus.DONE, text
    except (ValueError, PermissionError) as exc:
        return ActionStatus.FAILED, str(exc) or STATUS_LABELS[ActionStatus.FAILED]
    except Exception:  # the change may have reached the panel or the database: recorded as unknown, never repeated
        logger.exception("assistant change %s of kind %s has an unknown outcome", row.id, row.kind)
        return ActionStatus.UNKNOWN, UNKNOWN


async def decide(
    sessions: async_sessionmaker[AsyncSession], asker: Asker, action_id: int, *, approve: bool
) -> Card:
    """Apply or drop one prepared change and return its card; raises ``ValueError`` when it is not waiting."""
    async with sessions() as session:
        row = await _claim(session, asker, action_id, ActionStatus.RUNNING if approve else ActionStatus.CANCELLED)
    if not approve:
        return action_card(row)
    status, text = await _run(sessions, asker, row)
    async with sessions() as session:
        stored = await _load(session, asker, action_id)
        stored.status, stored.result = status.value, text
        await session.commit()
        return action_card(stored)
