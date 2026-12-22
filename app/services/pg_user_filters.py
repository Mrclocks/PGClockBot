"""What the user list may be filtered by, for the account that asks."""

from __future__ import annotations

from http import HTTPStatus

from app.services.pasarguard import PasarGuardClient, PasarGuardError
from app.services.pg_user_list import may_filter_by_admin
from app.services.plans_catalog import filter_groups_for_staff


async def filter_admin_names(client: PasarGuardClient, staff: dict) -> list[str] | None:
    """The owners to filter by, or ``None`` for an account that lists only its own users."""
    if not may_filter_by_admin(staff):
        return None
    return sorted(str(row["username"]) for row in await client.get_admins_simple() if row.get("username"))


async def filter_groups(client: PasarGuardClient, staff: dict) -> list[dict]:
    """The groups to offer; a role that may not list groups filters by the rest."""
    try:
        return filter_groups_for_staff(await client.get_groups_simple(), staff)
    except PasarGuardError as exc:
        if exc.status_code != HTTPStatus.FORBIDDEN:
            raise
        return []
