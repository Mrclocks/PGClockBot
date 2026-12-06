"""Admin-chosen usernames for new shops.

A shop's web login and its PasarGuard admin share one username, so a chosen name
must be valid for PasarGuard and free in both places before the admin is created.
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import PgStaffAccess, ResellerProfile
from app.services.web_auth import load_web_admin, validate_web_username

USERNAME_TAKEN = "این نام کاربری قبلاً گرفته شده — نام دیگری انتخاب کنید"
USERNAME_TAKEN_ON_PANEL = "این نام کاربری در پاسارگارد برای ادمین دیگری ثبت است — نام دیگری انتخاب کنید"
USERNAME_RESERVED = "این نام کاربری برای ادمین اصلی رزرو است"
PANEL_UNREACHABLE = "پاسارگارد در دسترس نیست و آزاد بودن نام بررسی نشد — کمی بعد دوباره تلاش کنید"


class AdminLookup(Protocol):
    async def get_admin_gate(self, username: str) -> tuple[str, dict | None]: ...


async def _is_taken_locally(session: AsyncSession, username: str) -> bool:
    reseller_hit = await session.scalar(
        select(ResellerProfile.id)
        .where(
            or_(
                func.lower(ResellerProfile.web_username) == username,
                func.lower(ResellerProfile.pg_admin_username) == username,
            )
        )
        .limit(1)
    )
    if reseller_hit is not None:
        return True
    staff_hit = await session.scalar(
        select(PgStaffAccess.id)
        .where(
            or_(
                func.lower(PgStaffAccess.web_username) == username,
                func.lower(PgStaffAccess.pg_username) == username,
            )
        )
        .limit(1)
    )
    return staff_hit is not None


async def check_chosen_shop_username(
    session: AsyncSession, raw: str, *, panel: AdminLookup | None
) -> str:
    """Return the cleaned name, or raise ``ValueError`` with a message for the admin.

    ``panel`` is given when a PasarGuard admin will be created under this name; an
    unreachable panel refuses rather than risking a clash with an existing admin.
    """
    cleaned, error = validate_web_username(raw, lowercase=True)
    if error:
        raise ValueError(error)
    owner_username = (load_web_admin().get("username") or "").strip().lower()
    if cleaned == owner_username:
        raise ValueError(USERNAME_RESERVED)
    if await _is_taken_locally(session, cleaned):
        raise ValueError(USERNAME_TAKEN)
    if panel is not None:
        gate, _admin = await panel.get_admin_gate(cleaned)
        if gate == "ok":
            raise ValueError(USERNAME_TAKEN_ON_PANEL)
        if gate != "missing":
            raise ValueError(PANEL_UNREACHABLE)
    return cleaned
