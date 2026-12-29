"""Bring the shops of moved representatives to life after the import: approval, when the owner asked for it, and their bots.

Both lists are written by the import and get shorter here. An application is taken off its list before it is
approved, so each is tried once and one that fails simply stays with the owner's open requests. A bot token waits
sealed until its owner has a shop, and is deleted as soon as the shop has it or Telegram no longer accepts it.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import ResellerProfile, Setting
from app.services.bot_link import SETTINGS_CHECK_TIMEOUT_SEC, read_bot_identity
from app.services.bot_migration.writer import APPROVE_KEY, BOTS_KEY
from app.services.link_errors import LinkFault
from app.services.outbound_proxy import ProxyRoute, route_http_client
from app.services.reseller_bots import start_reseller_bot_for_profile
from app.services.resellers import complete_reseller_setup
from app.services.secret_box import reveal_bot_token
from app.services.table_bulk_ext import bulk_reseller_app_action

logger = logging.getLogger(__name__)

APPROVALS_PER_RUN = 3  # each one creates an admin on the panel
RETRY_AFTER_FAILURE_SEC = 900
# Shops whose bot Telegram did not answer for lately; kept in memory so one of them never holds up the rest.
_retry_at: dict[int, float] = {}

Factory = async_sessionmaker[AsyncSession]
Identify = Callable[[str], Awaitable[dict[str, Any]]]


async def _identify(token: str) -> dict[str, Any]:
    async with route_http_client(ProxyRoute.TELEGRAM, timeout=SETTINGS_CHECK_TIMEOUT_SEC) as client:
        return await read_bot_identity(client, token)


def _parsed(raw: str | None, kind: type) -> Any:
    try:
        value = json.loads(raw or "")
    except ValueError:
        return kind()
    return value if isinstance(value, kind) else kind()


async def _take_applications(factory: Factory) -> list[int]:
    async with factory() as session:
        row = await session.scalar(select(Setting).where(Setting.key == APPROVE_KEY).with_for_update())
        if row is None:
            return []
        waiting = [int(value) for value in _parsed(row.value, list)]
        if len(waiting) > APPROVALS_PER_RUN:
            row.value = json.dumps(waiting[APPROVALS_PER_RUN:])
        else:
            await session.delete(row)
        await session.commit()
        return waiting[:APPROVALS_PER_RUN]


async def approve_moved_representatives(factory: Factory) -> int:
    """Approve one small batch the owner agreed to before the import; the number approved."""
    ids = await _take_applications(factory)
    if not ids:
        return 0
    async with factory() as session:
        approved, failed = await bulk_reseller_app_action(session, {}, ids, "approve")
    if failed:
        logger.warning("moved representatives left for the owner to approve: %s", failed)
    return approved


async def _ready_bot(session: AsyncSession) -> tuple[int, str] | None:
    """The first waiting token whose owner has a shop by now: (user id, sealed token)."""
    waiting = _parsed(await session.scalar(select(Setting.value).where(Setting.key == BOTS_KEY)), dict)
    due = [int(uid) for uid in waiting if _retry_at.get(int(uid), 0.0) <= time.monotonic()]
    if not due:
        return None
    ready = select(ResellerProfile.user_id).where(
        ResellerProfile.user_id.in_(due), ResellerProfile.is_active.is_(True), ResellerProfile.pg_admin_username.is_not(None),
    )
    uid = await session.scalar(ready.order_by(ResellerProfile.id).limit(1))
    return (int(uid), str(waiting[str(uid)])) if uid is not None else None


async def _forget_token(factory: Factory, user_id: int) -> None:
    async with factory() as session:
        row = await session.scalar(select(Setting).where(Setting.key == BOTS_KEY).with_for_update())
        if row is None:
            return
        waiting = _parsed(row.value, dict)
        waiting.pop(str(user_id), None)
        if waiting:
            row.value = json.dumps(waiting)
        else:
            await session.delete(row)
        await session.commit()


async def _save_bot(factory: Factory, user_id: int, token: str, me: dict[str, Any]) -> bool:
    """Give the shop its bot, unless the representative connected one meanwhile."""
    async with factory() as session:
        profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == user_id))
        if profile is None or profile.bot_token:
            return False
        try:
            await complete_reseller_setup(
                session, profile, bot_token=token, bot_username=str(me.get("username") or me["id"]),
                bot_telegram_id=int(me["id"]), bot_only=True,
            )
        except ValueError:
            logger.warning("the old bot of shop %s was refused", user_id, exc_info=True)
            return False
        profile_id = int(profile.id)
    await start_reseller_bot_for_profile(profile_id)
    return True


async def connect_moved_bot(factory: Factory, identify: Identify = _identify) -> bool:
    """Connect the bot of one approved representative; one small query when none waits."""
    async with factory() as session:
        ready = await _ready_bot(session)
    if ready is None:
        return False
    user_id, sealed = ready
    token = reveal_bot_token(sealed)
    me = await identify(token) if token else {"ok": False, "fault": LinkFault.LOGIN.value}
    if not me["ok"] and me.get("fault") != LinkFault.LOGIN.value:
        _retry_at[user_id] = time.monotonic() + RETRY_AFTER_FAILURE_SEC
        return False
    connected = bool(me["ok"] and token) and await _save_bot(factory, user_id, str(token), me)
    if not connected:
        logger.warning("the old bot of shop %s was not connected; its owner has to do it", user_id)
    await _forget_token(factory, user_id)
    return connected
