"""The owner's page for moving one representative to another package."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ResellerPlan, ResellerProfile
from app.services.db_safe import rollback_quiet
from app.services.numbers import parse_int
from app.services.owner_package_change import OWNER_WAYS, assert_owner, may_have_package, owner_change_view
from app.services.owner_package_invoice import settle_change
from app.services.platform_identity import deliverable_telegram_id, is_explicit_owner_staff
from app.services.representative_shares import parent_admin_of

logger = logging.getLogger(__name__)

NOT_FOUND = "نماینده یافت نشد"
BAD_FORM = "فرم ناقص است؛ صفحه را دوباره باز کنید"
FAILED = "تغییر بسته انجام نشد؛ اتصال پاسارگارد را بررسی و دوباره تلاش کنید"
# The columns behind these ids and amounts are 32-bit integers.
MAX_INT = 2**31 - 1


def _to(path: str, *, ok: str = "", err: str = "") -> RedirectResponse:
    mark = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{mark}{'err' if err else 'ok'}={quote(err or ok)}", status_code=303)


async def _load(session: AsyncSession, user_id: int) -> tuple[BotUser, ResellerProfile] | None:
    if not 0 < user_id <= MAX_INT:
        return None
    user = await session.get(BotUser, user_id)
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == user_id))
    return (user, profile) if user is not None and profile is not None else None


def _number(form: Mapping[str, Any], name: str) -> int:
    value = parse_int(str(form.get(name) or ""))
    if not 0 <= value <= MAX_INT:
        raise ValueError(BAD_FORM)
    return value


def _choice_from_form(form: Mapping[str, Any]) -> dict[str, Any]:
    """The submitted choice; each way carries the price the page showed for it."""
    way = str(form.get("way") or "")
    if way not in OWNER_WAYS:
        raise ValueError(BAD_FORM)
    try:
        return {
            "plan_id": _number(form, "plan_id"), "generation": _number(form, "generation"), "way": way,
            "payment": str(form.get("payment") or ""), "agreed_amount": _number(form, f"amount_{way}"),
        }
    except ValueError:
        raise ValueError(BAD_FORM) from None


async def package_door(session: AsyncSession, profile: ResellerProfile, staff: Mapping[str, Any]) -> dict[str, str] | None:
    """The package section of the edit window; ``None`` where there is no package the owner could change."""
    if not is_explicit_owner_staff(dict(staff)) or not may_have_package(profile):
        return None
    if await parent_admin_of(session, profile.pg_admin_username) is not None:
        return None
    plan = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
    return {"name": plan.name if plan is not None else "بدون بسته"}


def register_owner_package_pages(app: FastAPI, *, render: Callable, require_admin: Callable, get_db: Callable) -> None:
    @app.get("/resellers/{user_id}/package", response_class=HTMLResponse)
    async def owner_package_page(
        user_id: int, request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> Response:
        loaded = await _load(session, user_id)
        if loaded is None:
            return _to("/resellers", err=NOT_FOUND)
        user, profile = loaded
        try:
            assert_owner(staff)
            view = await owner_change_view(session, profile)
        except ValueError as exc:
            return _to(f"/resellers?edit={user_id}", err=str(exc))
        return render(request, "reseller_package.html", {
            "staff": staff, "user": user, "profile": profile, "view": view,
            "wallet": int(user.wallet_balance or 0),
            "has_telegram": deliverable_telegram_id(user.telegram_id) is not None,
            "flash_ok": request.query_params.get("ok"), "flash_err": request.query_params.get("err"),
        })

    @app.post("/resellers/{user_id}/package")
    async def owner_package_save(
        user_id: int, request: Request, staff: dict = Depends(require_admin), session: AsyncSession = Depends(get_db),
    ) -> Response:
        page = f"/resellers/{int(user_id)}/package"
        loaded = await _load(session, user_id)
        if loaded is None:
            return _to("/resellers", err=NOT_FOUND)
        user, profile = loaded
        try:
            assert_owner(staff)
            done = await settle_change(session, user=user, profile=profile, **_choice_from_form(await request.form()))
        except ValueError as exc:
            return _to(page, err=str(exc))
        except Exception:  # noqa: BLE001 - the detail stays in the log, the owner sees a safe text
            logger.exception("owner package change failed reseller=%s", user_id)
            await rollback_quiet(session)
            return _to(page, err=FAILED)
        return _to(f"/resellers?edit={int(user_id)}", ok=done)
