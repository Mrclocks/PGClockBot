"""Give a moved representative's customers' panel users to the representative's new PasarGuard admin.

In the old bot every panel user belonged to the main panel account. A shop here works as its own PasarGuard
admin, so once the owner approved a moved representative, their users change owner on the panel. The list of
users still to move is saved in a setting; giving a user to the same admin twice changes nothing, so a run
that was cut off simply goes on. Pay-as-you-go billing learns each user first and never charges it as new.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import PaygPanelSnapshot, ResellerProfile, Setting
from app.services.bot_migration.writer import HANDOVER_KEY
from app.services.pasarguard import PasarGuardError
from app.services.payg_reconcile import PanelUser, panel_user

logger = logging.getLogger(__name__)

USERS_PER_RUN = 100
MAX_FAILURES = 5  # one odd user must not stop the others, a panel that is down must
NOT_FOUND = 404
RETRY_AFTER_FAILURE_SEC = 1800
# Shops whose move the panel refused lately; kept in memory so one broken shop does not fill the log.
_retry_at: dict[int, float] = {}


@dataclass(slots=True)
class _Pass:
    """What one batch came to. ``done`` needs no more work: moved, or removed from the panel meanwhile."""

    done: set[int] = field(default_factory=set)
    failed: set[int] = field(default_factory=set)

    @property
    def should_stop(self) -> bool:
        return len(self.failed) >= MAX_FAILURES

    def note_error(self, panel_id: int, error: PasarGuardError) -> None:
        if error.status_code == NOT_FOUND:
            self.done.add(panel_id)
            return
        self.failed.add(panel_id)
        logger.warning("giving panel user %s to a representative failed", panel_id, exc_info=error)


def parse_handover(raw: str | None) -> dict[int, list[int]]:
    """Shop owner's user id -> panel user ids still to move."""
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        return {}
    if not isinstance(value, dict):
        return {}
    return {int(shop): _ints(ids) for shop, ids in value.items() if str(shop).isdigit() and isinstance(ids, list)}


def _ints(values: Iterable[object]) -> list[int]:
    return [value for value in values if isinstance(value, int) and not isinstance(value, bool)]


async def _ready_shop(session: AsyncSession) -> tuple[int, str, list[int]] | None:
    """The first waiting shop that has its own panel admin by now."""
    waiting = parse_handover(await session.scalar(select(Setting.value).where(Setting.key == HANDOVER_KEY)))
    due = [shop for shop, ids in waiting.items() if ids and _retry_at.get(shop, 0.0) <= time.monotonic()]
    if not due:
        return None
    row = (await session.execute(
        select(ResellerProfile.user_id, ResellerProfile.pg_admin_username)
        .where(
            ResellerProfile.user_id.in_(due), ResellerProfile.is_active.is_(True),
            ResellerProfile.pg_admin_username.is_not(None),
        )
        .order_by(ResellerProfile.id).limit(1)
    )).first()
    return (int(row.user_id), str(row.pg_admin_username), waiting[int(row.user_id)]) if row else None


async def remember_for_billing(session: AsyncSession, shop_id: int, users: list[PanelUser]) -> None:
    """Mark volume that was paid before these users came to a PAYG shop, so it is not charged again; the caller commits."""
    if not users:
        return
    now = datetime.now(timezone.utc)
    rows = [
        {
            "shop_id": shop_id, "pg_user_id": user.id, "pg_username": user.username, "data_limit": user.data_limit,
            "expire_ts": user.expire_ts, "used_traffic": user.used_traffic, "revision": 0, "seen_at": now,
        }
        for user in users
    ]
    await session.execute(insert(PaygPanelSnapshot).values(rows).on_conflict_do_nothing(
        index_elements=["shop_id", "pg_user_id"]
    ))


async def _save_pass(factory: async_sessionmaker[AsyncSession], shop_id: int, result: _Pass) -> None:
    """Take the finished users off the list; the failed ones go to its end, so they never hold up the rest."""
    async with factory() as session:
        row = await session.scalar(select(Setting).where(Setting.key == HANDOVER_KEY).with_for_update())
        if row is None:
            return
        waiting = parse_handover(row.value)
        left = [uid for uid in waiting.get(shop_id, []) if uid not in result.done]
        waiting[shop_id] = sorted(left, key=lambda uid: uid in result.failed)
        row.value = json.dumps({str(shop): ids for shop, ids in waiting.items() if ids})
        await session.commit()


async def _read_users(pg: Any, ids: list[int], result: _Pass) -> list[PanelUser]:
    """The panel users of ``ids``.

    A user missing from the list is asked for by id: only a clear «not found» means it is gone.
    """
    listed = await pg.list_users_by_ids(ids)
    rows = listed.get("users") if isinstance(listed, dict) else None
    found = {user.id: user for user in map(panel_user, rows if isinstance(rows, list) else []) if user is not None}
    for panel_id in ids:
        if panel_id in found:
            continue
        if result.should_stop:
            break
        try:
            user = panel_user(await pg.get_user_by_id(panel_id, use_cache=False))
        except PasarGuardError as exc:
            result.note_error(panel_id, exc)
            continue
        if user is not None and user.id == panel_id:
            found[panel_id] = user
        else:
            result.failed.add(panel_id)
    return [found[panel_id] for panel_id in ids if panel_id in found]


async def _move(pg: Any, admin: str, users: list[PanelUser], result: _Pass) -> None:
    for user in users:
        if result.should_stop:
            return
        try:
            await pg.set_owner_by_id(user.id, admin)
        except PasarGuardError as exc:
            result.note_error(user.id, exc)
        else:
            result.done.add(user.id)


async def run_shop_handover(factory: async_sessionmaker[AsyncSession], pg: Any) -> int:
    """Move one bounded batch; the number of users finished. One small query when nothing waits."""
    async with factory() as session:
        waiting = await _ready_shop(session)
    if waiting is None:
        return 0
    shop_id, admin, ids = waiting
    result = _Pass()
    users = await _read_users(pg, ids[:USERS_PER_RUN], result)
    if users:
        async with factory() as session:
            await remember_for_billing(session, shop_id, users)
            await session.commit()
        await _move(pg, admin, users, result)
    if not result.done:
        _retry_at[shop_id] = time.monotonic() + RETRY_AFTER_FAILURE_SEC
    await _save_pass(factory, shop_id, result)
    return len(result.done)
