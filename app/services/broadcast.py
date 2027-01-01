from __future__ import annotations

"""Admin broadcast / bulk messaging to bot users."""

import asyncio
import logging

from aiogram import Bot
from sqlalchemy import ColumnElement, and_, delete, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, BroadcastChange, BroadcastLog, Role
from app.services.main_menu_button import suppress_main_menu
from app.services.broadcast_audience import SEGMENT_LABELS
from app.services.shop_membership import shop_member_clause

logger = logging.getLogger("pgclock.broadcast")

# Labels of the stored ``audience`` key; the summary with filters lives in ``audience_spec``.
AUDIENCE_LABELS = SEGMENT_LABELS


def shop_scope_filter(*, shop_id: int | None):
    """Platform history is ``shop_id IS NULL``; a shop never sees NULL or another shop."""
    if shop_id is None:
        return BroadcastLog.shop_id.is_(None)
    return BroadcastLog.shop_id == int(shop_id)


async def list_broadcast_targets(
    session: AsyncSession,
    *,
    audience: str = "all",
) -> list[BotUser]:
    """Resolve recipients for a broadcast audience.

    ``users`` = customer-facing audience: role user **and** reseller.
    Dual-role shop owners (role=reseller) still receive «کاربران عادی» messages
    because they use the bot as customers too. Admins are excluded from ``users``.
    """
    q = select(BotUser).where(BotUser.is_blocked.is_(False), shop_member_clause(None))
    if audience == "users":
        q = q.where(BotUser.role.in_([Role.USER.value, Role.RESELLER.value]))
    elif audience == "resellers":
        q = q.where(BotUser.role == Role.RESELLER.value)
    elif audience == "admins":
        q = q.where(BotUser.role == Role.ADMIN.value)
    result = await session.execute(q.order_by(BotUser.id))
    return list(result.scalars().all())


async def list_broadcast_history(
    session: AsyncSession,
    *,
    limit: int = 50,
    shop_id: int | None = None,
) -> list[BroadcastLog]:
    """History for one tenant: platform when ``shop_id`` is None, else that shop only."""
    result = await session.execute(
        select(BroadcastLog)
        .where(shop_scope_filter(shop_id=shop_id))
        .order_by(BroadcastLog.id.desc())
        .limit(max(1, min(int(limit), 200)))
    )
    return list(result.scalars().all())


def _not_changing() -> ColumnElement[bool]:
    """No edit or removal of the sent message is still going through its chats."""
    return ~exists().where(BroadcastChange.broadcast_id == BroadcastLog.id, BroadcastChange.status == "open")


async def delete_broadcast_log(
    session: AsyncSession,
    log_id: int,
    *,
    shop_id: int | None = None,
) -> bool:
    """Delete a finished log in the caller's tenant. Active sends must be cancelled first.

    A message that is being edited or taken back stays too: its chats are found through this row.
    """
    result = await session.execute(
        delete(BroadcastLog).where(
            BroadcastLog.id == int(log_id),
            shop_scope_filter(shop_id=shop_id),
            BroadcastLog.status.not_in(("queued", "running")),
            _not_changing(),
        )
    )
    await session.commit()
    return result.rowcount == 1


async def clear_broadcast_history(
    session: AsyncSession,
    *,
    shop_id: int | None = None,
) -> int:
    """Remove finished history rows for one tenant only (never crosses shop/platform)."""
    finished = and_(BroadcastLog.status.not_in(("queued", "running")), _not_changing())
    scope = shop_scope_filter(shop_id=shop_id)
    count = await session.scalar(
        select(func.count()).select_from(BroadcastLog).where(finished, scope)
    ) or 0
    if count:
        await session.execute(delete(BroadcastLog).where(finished, scope))
        await session.commit()
    return int(count)


async def send_broadcast(
    bot: Bot,
    session: AsyncSession,
    *,
    text: str,
    audience: str = "all",
    delay: float = 0.05,
    created_by: str | None = None,
) -> dict:
    """Send HTML text to matching users and persist history. Returns counts."""
    body = (text or "").strip()
    if not body:
        raise ValueError("متن پیام خالی است")
    if len(body) > 4000:
        raise ValueError("متن پیام خیلی طولانی است (حداکثر ۴۰۰۰)")

    # Keyset chunks — avoid loading the entire audience into memory.
    chunk_size = 250
    ok = 0
    fail = 0
    total = 0
    last_id = 0
    while True:
        # The platform bot token only reaches platform customers; shop customers
        # belong to their shop's bot.
        q = select(BotUser).where(
            BotUser.is_blocked.is_(False),
            shop_member_clause(None),
            BotUser.id > last_id,
        )
        if audience == "users":
            q = q.where(BotUser.role.in_([Role.USER.value, Role.RESELLER.value]))
        elif audience == "resellers":
            q = q.where(BotUser.role == Role.RESELLER.value)
        elif audience == "admins":
            q = q.where(BotUser.role == Role.ADMIN.value)
        chunk = list(
            (
                await session.execute(q.order_by(BotUser.id).limit(chunk_size))
            ).scalars().all()
        )
        if not chunk:
            break
        for u in chunk:
            total += 1
            last_id = int(u.id)
            try:
                with suppress_main_menu():
                    await bot.send_message(u.telegram_id, body, parse_mode="HTML")
                ok += 1
            except Exception as e:
                fail += 1
                logger.debug("broadcast fail tg=%s: %s", u.telegram_id, e)
            if delay:
                await asyncio.sleep(delay)
        if len(chunk) < chunk_size:
            break

    log = BroadcastLog(
        audience=audience,
        text=body,
        is_html=True,
        total=total,
        ok_count=ok,
        fail_count=fail,
        created_by=(created_by or "")[:128] or None,
        # Already sent here; a queued row would make the background worker send it again.
        status="done",
        shop_id=None,
    )
    session.add(log)
    await session.commit()

    return {
        "total": total,
        "ok": ok,
        "fail": fail,
        "audience": audience,
        "log_id": log.id,
    }
