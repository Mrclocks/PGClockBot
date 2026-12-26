"""Give panel users to another admin in batches; repeating it is harmless.

The caller decides who may own whom. An admin's own usage counter follows the users: the panel adds
what a user used in this period to the new owner, unless the user had no owner at all.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.services.pasarguard import PasarGuardError, as_list

OWNER_BATCH = 100
NOT_FOUND = 404
# Older panels have no bulk route and answer with one of these.
NO_BULK_ROUTE = frozenset({404, 405})


async def users_on_panel(pg: Any, wanted: dict[int, str]) -> list[dict[str, Any]]:
    """The panel's own rows of these users (id -> name); an id that now belongs to another name is left out."""
    ids, found = sorted(wanted), []
    for start in range(0, len(ids), OWNER_BATCH):
        for row in as_list(await pg.list_users_by_ids(ids[start:start + OWNER_BATCH]), "users"):
            name = str(row.get("username") or "").strip().lower()
            if wanted.get(row.get("id")) == name:
                found.append(row)
    return found


async def _give_one(pg: Any, user_id: int, admin_username: str) -> None:
    try:
        await pg.set_owner_by_id(user_id, admin_username)
    except PasarGuardError as exc:
        if exc.status_code != NOT_FOUND:
            raise
        # Deleted on the panel meanwhile: nobody can own it any more.


async def give_users(pg: Any, user_ids: Sequence[int], admin_username: str) -> None:
    """Make ``admin_username`` the owner of these users; raises when the panel refuses or is silent."""
    for start in range(0, len(user_ids), OWNER_BATCH):
        batch = [int(uid) for uid in user_ids[start:start + OWNER_BATCH]]
        try:
            await pg.set_owner_in_bulk(batch, admin_username)
        except PasarGuardError as exc:
            # One user that is gone fails the whole batch.
            if exc.status_code not in NO_BULK_ROUTE:
                raise
            for user_id in batch:
                await _give_one(pg, user_id, admin_username)
