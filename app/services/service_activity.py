"""Keep each service's last connection and current-period usage cached for audience segments.

Segments such as «not connected lately» and «volume running out» are evaluated in SQL for thousands of
customers, so they cannot ask the panel per row. A periodic sweep walks the services by id in bounded
batches, reads them with the batched panel reader, and stores the connection time and the volume of the
current period (what the customer bought with the last renewal). Where it already holds a fresh panel
answer it also refreshes the quota cache. A service the panel did not answer for keeps its old values,
and the segments ignore values older than ``FRESH_FOR``, so a stale cache never picks a customer.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import UserService
from app.services.bot_user_admin import sync_service_quota_cache
from app.services.panel_user_batch import ID_CHUNK, panel_infos
from app.services.panel_values import byte_count, panel_time
from app.services.service_live_info import validate_service_info
from app.services.service_period import period_view

logger = logging.getLogger(__name__)

BATCH_SIZE = ID_CHUNK
BATCHES_PER_RUN = 10
# The sweep runs every SWEEP_MINUTES and reads up to BATCH_SIZE * BATCHES_PER_RUN services, so FRESH_FOR
# covers a full pass over 96,000 services; larger panels simply leave the oldest rows out of the segments.
SWEEP_MINUTES = 30
FRESH_FOR = timedelta(hours=48)


@dataclass(frozen=True, slots=True)
class SweepResult:
    read: int
    next_after_id: int  # where the next run starts; 0 after the last service


def record_activity(service: UserService, info: dict[str, Any], *, now: datetime) -> bool:
    """Store the connection and current-period volume of one panel answer on ``service``.

    An answer without both fields (an error, or a lookup that does not report them) changes nothing:
    a missing ``online_at`` must not be stored as «never connected».
    """
    if info.get("error") or "online_at" not in info or "used_traffic" not in info:
        return False
    view = period_view(info, service)
    service.activity_online_at = panel_time(info.get("online_at"))
    service.activity_used_bytes = byte_count(view.get("used_traffic"))
    service.activity_limit_bytes = byte_count(view.get("data_limit"))
    service.activity_synced_at = now
    return True


def _refresh_quota_cache(service: UserService, info: dict[str, Any]) -> None:
    cached = validate_service_info(info)
    if cached.get("status") and "expire" in cached:
        sync_service_quota_cache(service, info=cached)


async def _batch(session: AsyncSession, after_id: int) -> list[UserService]:
    return list((await session.scalars(
        select(UserService).where(
            UserService.id > after_id,
            UserService.pg_user_id.is_not(None),
            UserService.subscription_token.is_not(None),
            UserService.is_cancelled.is_(False),
            UserService.panel_missing_at.is_(None),
        ).order_by(UserService.id).limit(BATCH_SIZE)
    )).all())


async def sweep_service_activity(
    session: AsyncSession, pg: Any, *, now: datetime, after_id: int = 0, batches: int = BATCHES_PER_RUN,
) -> SweepResult:
    """Read up to ``batches`` batches of services after ``after_id`` and cache what the panel answered."""
    read = 0
    for _ in range(batches):
        services = await _batch(session, after_id)
        if not services:
            return SweepResult(read, 0)
        # No transaction stays open while the panel is read; loaded rows stay usable.
        await session.commit()
        infos = await panel_infos(pg, services)
        for service, info in zip(services, infos, strict=True):
            if not info:
                continue
            _refresh_quota_cache(service, info)
            read += record_activity(service, info, now=now)
        await session.commit()
        after_id = int(services[-1].id)
        if len(services) < BATCH_SIZE:
            return SweepResult(read, 0)
    return SweepResult(read, after_id)
