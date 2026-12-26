"""An otherwise empty panel for tests of a representative's removal that are not about its customers."""

from __future__ import annotations

from unittest.mock import AsyncMock

ROOT = {"username": "root", "role": {"id": 1, "name": "owner", "is_owner": True}}


def empty_panel(delete_admin: AsyncMock | None = None) -> AsyncMock:
    """Every admin is there, active and without users; ``delete_admin`` is what its removal answers."""
    pg = AsyncMock()
    pg.get_current_admin.return_value = dict(ROOT)
    pg.get_admin_gate.return_value = ("ok", {"status": "active", "data_limit": 0, "used_traffic": 0})
    pg.list_users_of_admin.return_value = {"users": [], "total": 0}
    pg.delete_admin = delete_admin or AsyncMock(return_value=None)
    return pg
