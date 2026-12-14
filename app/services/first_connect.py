"""«تبریک! متصل شدی»: one message when a service that was waiting for its first connection connects.

A service sold «on hold» starts its clock at the first connection. A scheduled run reads the
services still watched from the panel in batches, least recently checked first:

* still on hold: remember that it was seen waiting (``on_hold_seen_at``) and check it again later;
* connected after it was seen waiting: record the first connection, claim the service
  (``UPDATE ... WHERE first_connect_done_at IS NULL``) and queue one customer notice;
* anything else (an ordinary service, or one never seen waiting): end the watch quietly.

The claim and the queued notice commit together, so a crash or a second run never queues it twice.
The customer notice queue sends it in throttled steps and keeps its delivery state: it waits out a
Telegram flood limit, skips a customer who blocked the bot, and moves an unknown outcome to review
instead of sending again.
A service that connects before any run saw it waiting is not congratulated; the watch window and
the run interval keep that gap short.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, UserService
from app.services.customer_notice_queue import add_notice
from app.services.first_connect_texts import ACTION, ENABLED_KEY
from app.services.formatting import is_on_hold_status
from app.services.panel_user_batch import panel_infos
from app.services.panel_values import panel_time
from app.services.users import get_all_settings, on

logger = logging.getLogger(__name__)

# How often the scheduler runs the watch (app/jobs/scheduler.py).
CHECK_INTERVAL_MINUTES = 5
# On-hold services older than this are no longer watched.
WATCH_DAYS = 90
BATCH_SIZE = 100
MAX_BATCHES = 5


class Outcome:
    """What one panel answer means for a watched service."""

    WAITING = "waiting"
    CONNECTED = "connected"
    CLOSE = "close"


@dataclass(frozen=True, slots=True)
class WatchItem:
    service: UserService
    owner: BotUser | None
    ui: dict[str, str]


def is_connected(info: dict[str, Any]) -> bool:
    """True when the panel shows the service has connected at least once."""
    if panel_time(info.get("online_at")) is not None:
        return True
    used = info.get("used_traffic")
    return isinstance(used, int) and not isinstance(used, bool) and used > 0


def classify(info: dict[str, Any], *, seen_waiting: bool) -> str:
    if is_on_hold_status(info.get("status")):
        return Outcome.WAITING
    if seen_waiting and is_connected(info):
        return Outcome.CONNECTED
    return Outcome.CLOSE


async def _candidates(session: AsyncSession, now: datetime, skipped: set[int]) -> list[UserService]:
    query = (
        select(UserService)
        .where(
            UserService.first_connect_done_at.is_(None),
            # Services marked waiting during this run are not read twice in it.
            (UserService.on_hold_seen_at.is_(None)) | (UserService.on_hold_seen_at < now),
            UserService.created_at > now - timedelta(days=WATCH_DAYS),
            UserService.pg_user_id.is_not(None),
            UserService.is_cancelled.is_(False),
            UserService.shop_needs_review.is_(False),
        )
        .order_by(UserService.on_hold_seen_at.asc().nulls_first(), UserService.id)
        .limit(BATCH_SIZE)
    )
    if skipped:
        query = query.where(UserService.id.not_in(skipped))
    return list(await session.scalars(query))


async def _watch_items(session: AsyncSession, services: list[UserService]) -> list[WatchItem]:
    """Each service with its customer and its shop's settings, read in one query per kind."""
    owners = {
        int(user.id): user
        for user in await session.scalars(select(BotUser).where(BotUser.id.in_({s.bot_user_id for s in services})))
    }
    settings: dict[int | None, dict[str, str]] = {}
    items = []
    for service in services:
        shop = int(service.shop_id) if service.shop_id else None
        if shop not in settings:
            settings[shop] = await get_all_settings(session, reseller_id=shop)
        items.append(WatchItem(service, owners.get(int(service.bot_user_id)), settings[shop]))
    return items


async def _close(session: AsyncSession, service_ids: list[int], now: datetime) -> None:
    if service_ids:
        await session.execute(
            update(UserService)
            .where(UserService.id.in_(service_ids), UserService.first_connect_done_at.is_(None))
            .values(first_connect_done_at=now)
            .execution_options(synchronize_session=False)
        )


async def _mark_waiting(session: AsyncSession, service_ids: list[int], now: datetime) -> None:
    if service_ids:
        await session.execute(
            update(UserService)
            .where(UserService.id.in_(service_ids), UserService.first_connect_done_at.is_(None))
            .values(on_hold_seen_at=now)
            .execution_options(synchronize_session=False)
        )


async def claim_first_connect(session: AsyncSession, item: WatchItem, *, connected_at: datetime, now: datetime) -> bool:
    """End the watch, record the first connection and queue the notice in one commit.

    Returns whether a notice was queued; False when another run claimed the service first or the
    customer cannot be messaged.
    """
    service, owner = item.service, item.owner
    claim = await session.execute(
        update(UserService)
        .where(UserService.id == int(service.id), UserService.first_connect_done_at.is_(None))
        .values(first_connect_done_at=now, first_connected_at=connected_at)
        .execution_options(synchronize_session=False)
    )
    queued = claim.rowcount == 1 and owner is not None and not owner.is_blocked
    if queued:
        add_notice(
            session, shop_id=int(service.shop_id) if service.shop_id else None, bot_user_id=int(owner.id),
            telegram_id=int(owner.telegram_id), action=ACTION, service_name=service.pg_username or "",
            reason="", service_id=int(service.id),
        )
    await session.commit()
    return queued


async def _settle_batch(
    session: AsyncSession,
    items: list[WatchItem],
    infos: list[dict[str, Any] | None],
    now: datetime,
) -> tuple[int, set[int]]:
    """Apply one batch of panel answers; returns how many notices were queued and the unread services."""
    waiting, closed, connected, unread = [], [], [], set()
    for item, info in zip(items, infos, strict=True):
        if info is None:
            unread.add(int(item.service.id))
            continue
        outcome = classify(info, seen_waiting=item.service.on_hold_seen_at is not None)
        if outcome == Outcome.WAITING:
            waiting.append(int(item.service.id))
        elif outcome == Outcome.CONNECTED:
            connected.append((item, panel_time(info.get("online_at")) or now))
        else:
            closed.append(int(item.service.id))
    await _mark_waiting(session, waiting, now)
    await _close(session, closed, now)
    await session.commit()
    queued = 0
    for item, connected_at in connected:
        queued += int(await claim_first_connect(session, item, connected_at=connected_at, now=now))
    return queued, unread


async def run_first_connect_watch(session: AsyncSession, pg: Any, *, now: datetime | None = None) -> int:
    """Check one bounded slice of watched services; returns how many notices were queued."""
    now = now or datetime.now(timezone.utc)
    queued = 0
    skipped: set[int] = set()
    for _ in range(MAX_BATCHES):
        services = await _candidates(session, now, skipped)
        if not services:
            break
        items = await _watch_items(session, services)
        enabled = [item for item in items if on(item.ui.get(ENABLED_KEY, "1"))]
        # A shop with the notice off is not read from the panel; its services leave the watch.
        await _close(session, [int(item.service.id) for item in items if not on(item.ui.get(ENABLED_KEY, "1"))], now)
        # No connection waits idle in a transaction on the panel (sessions do not expire on commit).
        await session.commit()
        infos = await panel_infos(pg, [item.service for item in enabled])
        batch_queued, unread = await _settle_batch(session, enabled, infos, now)
        queued += batch_queued
        skipped |= unread
        if len(services) < BATCH_SIZE:
            break
    return queued
