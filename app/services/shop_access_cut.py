"""Turn a shop's panel admin and customers off when its time or balance ends, and back on afterwards.

Used by the subscription expiry and the PAYG suspension. Both save the users they are about to turn
off before the first panel call and keep an "unfinished" mark until the panel confirmed every step,
so a panel that is down at that moment only delays the cut or the return; the scheduler finishes it.
Only what this mechanism turned off comes back: a user that was already off stays off.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AccountHold, AccountHoldItem, ServiceHold, UserService
from app.services.account_hold_guard import OPEN_STATUSES as OPEN_HOLDS
from app.services.account_hold_guard import defer_reenable_to_holds
from app.services.panel_identity import still_on_panel
from app.services.pasarguard import PasarGuardError
from app.services.service_freeze_guard import frozen_pg_user_ids

logger = logging.getLogger(__name__)

USER_PAGE = 200
USER_LIST_CAP = 50_000
GONE = 404


class PanelUsersUnreadable(RuntimeError):
    """The panel did not give the admin's whole user list, so nobody can be left out silently."""


def parse_id_list(raw: str | None) -> list[int]:
    """Panel user ids saved as a JSON list; anything unreadable is left out."""
    try:
        data = json.loads(raw) if raw else []
    except ValueError:
        return []
    ids: list[int] = []
    for item in data if isinstance(data, list) else []:
        try:
            ids.append(int(item))
        except (TypeError, ValueError):
            continue
    return ids


def dump_id_list(ids: Iterable[int]) -> str:
    return json.dumps(sorted({int(i) for i in ids}), separators=(",", ":"))


async def _owned_users(pg: Any, admin_username: str) -> dict[int, bool]:
    """Every panel user of this admin and whether it is on."""
    users: dict[int, bool] = {}
    for offset in range(0, USER_LIST_CAP, USER_PAGE):
        try:
            data = await pg.get_users(admin=admin_username, limit=USER_PAGE, offset=offset)
        except Exception as exc:
            raise PanelUsersUnreadable(admin_username) from exc
        page = (data.get("users") or data.get("items") or []) if isinstance(data, dict) else data
        if not isinstance(page, list):
            raise PanelUsersUnreadable(admin_username)
        for user in page:
            if isinstance(user, dict) and str(user.get("id", "")).isdigit():
                users[int(user["id"])] = str(user.get("status") or "").lower() != "disabled"
        if len(page) < USER_PAGE:
            return users
    raise PanelUsersUnreadable(admin_username)


async def _off_only_for_now(session: AsyncSession, ids: set[int]) -> set[int]:
    """Users that are off because of an open hold or freeze: they belong to the cut, or its end would turn them on."""
    if not ids:
        return set()
    account = select(AccountHoldItem.pg_user_id).join(AccountHold, AccountHold.id == AccountHoldItem.hold_id).where(
        AccountHoldItem.pg_user_id.in_(ids), AccountHold.status.in_(OPEN_HOLDS),
        AccountHoldItem.state.in_(("sending", "disabled", "enabling")),
    )
    service = select(ServiceHold.pg_user_id).where(
        ServiceHold.pg_user_id.in_(ids), ServiceHold.status.not_in(("released", "closed")),
        ServiceHold.restore_status.is_not(None),
    )
    held = {int(i) for i in await session.scalars(account)} | {int(i) for i in await session.scalars(service)}
    return held | await frozen_pg_user_ids(session, ids)


async def users_to_cut(session: AsyncSession, pg: Any, admin_username: str) -> list[int]:
    """Panel users the cut must turn off and later bring back; raises ``PanelUsersUnreadable``."""
    users = await _owned_users(pg, admin_username)
    running = {uid for uid, is_on in users.items() if is_on}
    return sorted(running | await _off_only_for_now(session, set(users) - running))


async def _cancelled_users(session: AsyncSession, ids: set[int]) -> set[int]:
    """Users whose service was cancelled (and refunded) while the shop was off."""
    if not ids:
        return set()
    rows = (await session.execute(
        select(UserService.pg_user_id, or_(UserService.is_cancelled, UserService.cancellation_pending))
        .where(UserService.pg_user_id.in_(ids), still_on_panel())
    )).all()
    return {int(uid) for uid, over in rows if over} - {int(uid) for uid, over in rows if not over}


async def users_kept_off(session: AsyncSession, ids: Iterable[int]) -> set[int]:
    """Users a bulk return must skip: frozen, held (the hold takes them over) or cancelled. The caller commits."""
    wanted = {int(i) for i in ids}
    cancelled = await _cancelled_users(session, wanted)
    kept = cancelled | await frozen_pg_user_ids(session, wanted)
    return kept | await defer_reenable_to_holds(session, wanted - cancelled)


async def set_admin_status(pg: Any, admin_username: str, *, enabled: bool) -> bool:
    """Switch the panel admin; False when the panel did not confirm it (a deleted admin counts as done)."""
    try:
        await pg.modify_admin(admin_username, {"status": "active" if enabled else "disabled"})
    except Exception as exc:
        if isinstance(exc, PasarGuardError) and exc.status_code == GONE:
            return True
        logger.warning("panel admin %s: enabled=%s not confirmed", admin_username, enabled, exc_info=True)
        return False
    return True


async def switch_user(pg: Any, user_id: int, *, enabled: bool) -> bool:
    """Switch one panel user; False when the panel did not confirm it (a deleted user counts as done)."""
    try:
        await pg.set_disabled_by_id(int(user_id), not enabled)
    except Exception as exc:
        if isinstance(exc, PasarGuardError) and exc.status_code == GONE:
            return True
        logger.warning("panel user %s: enabled=%s not confirmed", user_id, enabled, exc_info=True)
        return False
    return True


async def bring_users_back(session: AsyncSession, pg: Any, ids: Iterable[int]) -> tuple[int, list[int], int]:
    """Turn these users on again: how many came back, which the panel did not confirm, how many stay off."""
    wanted = sorted({int(i) for i in ids})
    kept = await users_kept_off(session, wanted)
    back = [uid for uid in wanted if uid not in kept]
    failed = [uid for uid in back if not await switch_user(pg, uid, enabled=True)]
    return len(back) - len(failed), failed, len(wanted) - len(back)
