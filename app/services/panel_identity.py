"""Make sure a panel user id still belongs to the service that saved it.

PasarGuard may give the id of a deleted user to the next user it creates (some databases do, and so does
a panel put back from an older backup). A username never changes, so the name saved with the service
tells whose id it is. ``for_service`` wraps a panel client: a user with another name answers like a
deleted one (404), so a leftover service can never show, change or delete someone else's account.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from functools import partial
from typing import Any, Protocol

from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.db.models import UserService
from app.services.pasarguard import PasarGuardError
from app.services.pg_read_cache import uncached_reads

logger = logging.getLogger(__name__)

NOT_FOUND = 404
# Client methods whose first argument is a panel user id; the read is checked by its own answer.
WRITES = frozenset({
    "modify_user_by_id", "modify_user_with_template", "delete_user_by_id", "reset_user_by_id", "revoke_sub_by_id",
    "set_disabled_by_id", "set_owner_by_id", "get_user_hwids", "delete_user_hwid", "reset_user_hwids",
})


class LinkedService(Protocol):
    pg_user_id: int | None
    pg_username: str | None


class PanelUserReplaced(PasarGuardError):
    """The saved id now belongs to another user: the service's own user is gone."""

    def __init__(self) -> None:
        super().__init__("panel user id belongs to another user", NOT_FOUND, {"detail": "User not found"})


def _norm(name: object) -> str:
    return str(name or "").strip().lower()


def is_other_user(pg_username: str | None, record: object) -> bool:
    """Whether a panel record names somebody else; a missing name on either side proves nothing."""
    wanted = _norm(pg_username)
    got = _norm(record.get("username")) if isinstance(record, dict) else ""
    return bool(wanted and got) and wanted != got


class ServicePanel:
    """A panel client that touches one user id only while it still carries the expected name.

    Made for one operation: after an answer with the right name, later calls are not checked again.
    """

    def __init__(self, client: Any, user_id: int, username: str) -> None:
        self._client = client
        self._user_id = user_id
        self._username = username
        self._is_confirmed = False

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._client, name)
        return partial(self._checked_write, target) if name in WRITES else target

    def _confirm(self, record: object) -> None:
        if is_other_user(self._username, record):
            logger.warning("panel user id %s now belongs to another user; treated as deleted", self._user_id)
            raise PanelUserReplaced()
        self._is_confirmed = True

    async def get_user_by_id(self, user_id: int, **options: Any) -> Any:
        record = await self._client.get_user_by_id(user_id, **options)
        if int(user_id) == self._user_id:
            self._confirm(record)
        return record

    async def _checked_write(
        self, call: Callable[..., Awaitable[Any]], user_id: int, *args: Any, **options: Any
    ) -> Any:
        if int(user_id) == self._user_id and not self._is_confirmed:
            with uncached_reads():
                self._confirm(await self._client.get_user_by_id(self._user_id))
        return await call(user_id, *args, **options)


def for_panel_user(client: Any, pg_user_id: int | None, pg_username: str | None) -> Any:
    """``client`` tied to one saved id and name; unchanged when either was never saved."""
    if not pg_user_id or not _norm(pg_username):
        return client
    return ServicePanel(client, int(pg_user_id), str(pg_username))


def for_service(client: Any, service: LinkedService) -> Any:
    return for_panel_user(client, service.pg_user_id, service.pg_username)


def still_on_panel() -> ColumnElement[bool]:
    """For queries that find a service by its panel user id alone: skip those whose user is gone."""
    return UserService.panel_missing_at.is_(None)


async def mark_replaced_services(session: AsyncSession, pg_user_id: int | None, pg_username: str | None) -> int:
    """Services that still hold the id a new panel user just got: their own user is gone. The caller commits.

    Only the reversible «removed from the panel» mark is set; the presence scan clears it when the
    panel shows the old user again.
    """
    name = _norm(pg_username)
    if not pg_user_id or not name:
        return 0
    result = await session.execute(
        update(UserService)
        .where(
            UserService.pg_user_id == int(pg_user_id), UserService.panel_missing_at.is_(None),
            func.coalesce(func.trim(UserService.pg_username), "") != "",
            func.lower(func.trim(UserService.pg_username)) != name,
        )
        .values(panel_missing_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)
