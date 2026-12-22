"""What the PasarGuard pages share: the acting account's client, scope checks, filters and safe error texts."""

from __future__ import annotations

import logging
from urllib.parse import quote

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.pasarguard import (
    PasarGuardClient,
    PasarGuardError,
    get_pg,
    get_pg_for_reseller,
)
from app.services.pg_access import (
    staff_pg_writes,
    staff_user_actions,
)
from app.services.redact import user_safe_error
from app.services.shop_scope import is_platform_admin, shop_owner_id

logger = logging.getLogger(__name__)


def _q(msg: str) -> str:
    return quote(str(msg), safe="")


async def _staff_pg(session: AsyncSession, staff: dict):
    """Return (client, as_owner) for mutations (Phase C2 + C5 + Hybrid + 2C).

    - Platform admin → env credentials; ``as_owner`` only when PG account is owner
    - Reseller → shop PG admin credentials (as_owner=False)
    - pg_staff → own PG credentials when stored (as_owner=False); else fail closed
    - principal (Level-1) → own OrgPrincipal PG credentials (as_owner=False)
    """
    if is_platform_admin(staff):
        return get_pg(), bool(staff.get("pg_is_owner"))
    rid = shop_owner_id(staff)
    if rid:
        return await get_pg_for_reseller(session, int(rid)), False
    if staff.get("role") == "pg_staff":
        from app.services.pasarguard import get_pg_for_staff

        return await get_pg_for_staff(
            session,
            pg_username=staff.get("pg_admin_username"),
            staff_id=staff.get("pg_staff_id"),
        ), False
    if staff.get("role") == "principal":
        from app.services.pasarguard import get_pg_for_principal

        return await get_pg_for_principal(
            session,
            principal_id=staff.get("org_principal_id"),
            pg_username=staff.get("pg_admin_username"),
        ), False
    raise PasarGuardError(
        "تغییر در پاسارگارد بدون اعتبارنامه اختصاصی ممکن نیست. "
        "علت محتمل: رمز ادمین فرعی هنوز با پاسارگارد همگام نشده. "
        "راه حل: ادمین اصلی از «ادمین‌ها» دسترسی ادمین فرعی را با رمز جدید ویرایش کند."
    )


async def _assert_owned_user(
    staff: dict, user_id: int, *, session: AsyncSession | None = None
) -> dict | None:
    """Fetch a PG user only when the staff principal is allowed to see/mutate it.

    Object-level check after load (H1). Non-owner without ``pg_admin_username``
    → deny (M6). Unknown ownership on the user payload → deny.
    Never uses Owner credentials for reseller/pg_staff.
    """
    from app.services.pg_user_scope import (
        is_full_pg_owner,
        pg_user_in_staff_scope,
        staff_pg_username,
    )

    info: dict | None = None

    if is_full_pg_owner(staff):
        raw = await get_pg().get_user_by_id(user_id)
        return raw if isinstance(raw, dict) else None

    # Limited / Hybrid / reseller / pg_staff — must have own PG identity
    if not staff_pg_username(staff):
        return None

    rid = shop_owner_id(staff)
    if rid and session is not None:
        try:
            pg = await get_pg_for_reseller(session, int(rid))
            raw = await pg.get_user_by_id(user_id)
            info = raw if isinstance(raw, dict) else None
        except Exception:
            return None
    elif staff.get("role") == "pg_staff" and session is not None:
        try:
            from app.services.pasarguard import get_pg_for_staff

            pg = await get_pg_for_staff(
                session,
                pg_username=staff.get("pg_admin_username"),
                staff_id=staff.get("pg_staff_id"),
            )
            raw = await pg.get_user_by_id(user_id)
            info = raw if isinstance(raw, dict) else None
        except Exception:
            return None
    elif staff.get("role") == "principal" and session is not None:
        try:
            from app.services.pasarguard import get_pg_for_principal

            pg = await get_pg_for_principal(
                session,
                principal_id=staff.get("org_principal_id"),
                pg_username=staff.get("pg_admin_username"),
            )
            raw = await pg.get_user_by_id(user_id)
            info = raw if isinstance(raw, dict) else None
        except Exception:
            return None
    elif _is_admin(staff):
        # Hybrid limited platform admin: env client fetch, then ownership assert
        try:
            raw = await get_pg().get_user_by_id(user_id)
            info = raw if isinstance(raw, dict) else None
        except Exception:
            return None
    else:
        return None

    if info is None:
        return None
    if not pg_user_in_staff_scope(info, staff):
        return None
    return info


def _load_failure(exc: Exception) -> str:
    """Why a list could not be read, safe to show; the detail goes to the log."""
    from app.services.pg_read import PgReadDenied

    if isinstance(exc, PgReadDenied):
        return exc.message
    logger.warning("pg list read failed", exc_info=exc)
    return user_safe_error(exc, fallback="خواندن از پاسارگارد ممکن نشد.")


def _pg_err(exc: Exception) -> str:
    if isinstance(exc, PasarGuardError):
        return _q(exc.user_message(fallback="خطا در ارتباط با پاسارگارد"))
    return _q(exc)


def _is_admin(staff: dict) -> bool:
    return staff.get("role") == "admin"


async def staff_pg_client(session: AsyncSession, staff: dict) -> PasarGuardClient:
    """The signed-in account's own PasarGuard client."""
    client, _as_owner = await _staff_pg(session, staff)
    return client


def _filter_templates(items: list[dict], staff: dict) -> list[dict]:
    from app.services.plans_catalog import filter_templates_for_staff

    return filter_templates_for_staff(items, staff)


def _filter_groups(items: list[dict], staff: dict) -> list[dict]:
    from app.services.plans_catalog import filter_groups_for_staff

    return filter_groups_for_staff(items, staff)


def _pg_ctx(staff: dict, **extra) -> dict:
    from app.services.pg_read import effective_pg_menu_keys

    writes = staff_pg_writes(staff)
    actions = staff_user_actions(staff)
    pg_perms = effective_pg_menu_keys(staff)
    # Sidebar reads staff.pg_permissions — keep menu/data aligned (C1 + Hybrid).
    staff_view = dict(staff)
    staff_view["pg_permissions"] = list(pg_perms)
    ctx = {
        "staff": staff_view,
        "is_admin": _is_admin(staff),
        "pg_perms": pg_perms,
        "pg_writes": writes,
        "pg_user_actions": actions,
        "pg_access": staff.get("pg_access") or {},
        "pg_is_owner": bool(staff.get("pg_is_owner")),
    }
    ctx.update(extra)
    return ctx
