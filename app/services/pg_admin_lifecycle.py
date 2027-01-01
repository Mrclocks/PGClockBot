"""Creating and deleting a plain PasarGuard admin from the bot, with the checks of the web «ادمین‌ها» page.

An admin that belongs to a shop is never deleted here: that also closes the shop, which the reseller's own page does
with its own warnings. The role and traffic ceiling of the account the bot uses is enforced before the panel is asked.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.credential_policy import validate_credentials
from app.services.db_safe import rollback_quiet
from app.services.pg_access import staff_may_change_pg_admins
from app.services.pg_admin_create import NewAdminForm, apply_checked_admin_fields
from app.services.pg_admin_edit import NOT_ALLOWED, NOTE_MAX, NOTE_TOO_LONG, AdminEditRefused, load_editable_admin
from app.services.pg_admin_visibility import forget_admin_creation, record_admin_creation
from app.services.pg_staff_access import revoke_web_access

logger = logging.getLogger(__name__)

DEFAULT_NOTE = "created from PGClockBot"


@dataclass(frozen=True, slots=True)
class NewPlainAdmin:
    """The typed fields of a new admin."""

    username: str
    password: str
    role_raw: str
    data_limit_gb: str
    note: str


def assert_may(staff: dict[str, Any], action: str) -> None:
    if not staff_may_change_pg_admins(staff, action):
        raise AdminEditRefused(NOT_ALLOWED)


async def create_plain_admin(session: AsyncSession, client: Any, staff: dict[str, Any], form: NewPlainAdmin) -> str:
    """Create the admin on the panel; the username it was created with."""
    assert_may(staff, "create")
    username, error = validate_credentials(form.username, form.password, lowercase_username=False)
    if error:
        raise AdminEditRefused(error)
    note = form.note.strip()
    if len(note) > NOTE_MAX:
        raise AdminEditRefused(NOTE_TOO_LONG)
    payload: dict[str, Any] = {"username": username, "password": form.password, "note": note or DEFAULT_NOTE}
    await apply_checked_admin_fields(client, payload, NewAdminForm(
        role_raw=form.role_raw, sudo_requested=False, data_limit_gb=form.data_limit_gb, max_users="", max_hwid_per_user="",
    ))
    await client.create_admin(payload)
    try:
        # A panel account that does not own the panel lists only the admins it is known to have made.
        await record_admin_creation(session, pg_username=username, created_by=staff.get("pg_admin_username"))
        await session.commit()
    except SQLAlchemyError:
        logger.warning("could not record the new PasarGuard admin %s", username, exc_info=True)
        await rollback_quiet(session)
    return username


async def load_deletable_admin(session: AsyncSession, client: Any, staff: dict[str, Any], username: str) -> str:
    """The admin's own spelling of its name; ``ValueError`` with a safe message when it may not be deleted here."""
    assert_may(staff, "delete")
    # The same limits as an edit: never the owner, the bot's own account, a shop's admin or one above the account.
    return (await load_editable_admin(session, client, username)).username


async def delete_plain_admin(session: AsyncSession, client: Any, staff: dict[str, Any], username: str) -> str:
    """Delete the admin on the panel, then its web login here."""
    name = await load_deletable_admin(session, client, staff, username)
    await client.delete_admin(name)
    await forget_deleted_admin(session, name)
    return name


async def forget_deleted_admin(session: AsyncSession, name: str) -> None:
    """Remove what is kept here about an admin the panel no longer has, its web login included."""
    try:
        await forget_admin_creation(session, pg_username=name)
        await session.commit()
        await revoke_web_access(session, name)
    except SQLAlchemyError:
        logger.warning("could not clean up after the deleted PasarGuard admin %s", name, exc_info=True)
        await rollback_quiet(session)
