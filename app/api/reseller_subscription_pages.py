"""«اشتراک من»: a shop owner's own package in the web panel (renew, move package, extras).

Thin routes over ``app.services.reseller_package`` and ``app.services.reseller_capacity``,
the same rules the bot uses. Only the shop owner's session (role ``reseller``) reaches
it; the shop comes from that session, never from the form. Everything is paid from the
owner's wallet.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from urllib.parse import quote

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import BotUser, ResellerPlan, ResellerProfile
from app.services.db_safe import rollback_quiet
from app.services.package_schedule import cancel_scheduled, schedule_package
from app.services.package_upgrade import upgrade_package
from app.services.redact import user_safe_error
from app.services.reseller_capacity import (
    buy_extra_gb,
    buy_extra_users,
    plan_allows_buy_extra,
    plan_extra_gb_price,
    plan_extra_user_price,
)
from app.services.reseller_plan_extra_packs import (
    KIND_GB,
    KIND_USERS,
    active_amounts_for_plan,
)
from app.services.representative_desk import own_share
from app.services.reseller_package import package_overview, renew_package, renewal_effect
from app.services.subscription_card import package_card, share_card

logger = logging.getLogger(__name__)

PAGE = "/my-subscription"
_ID_MAX = 2**31 - 1


def _back(*, ok: str = "", err: str = "") -> RedirectResponse:
    query = f"ok={quote(ok)}" if ok else f"err={quote(err)}"
    return RedirectResponse(f"{PAGE}?{query}", status_code=303)


async def shop_owner_context(session: AsyncSession, staff: dict) -> tuple[BotUser, ResellerProfile]:
    """The shop owner's profile; staff sessions and other roles get a 403.

    Do not require ``profile.is_active`` here: the expiry tick flips that flag off, and the
    owner must still open this page to renew. Soft-deactivate while the clock is open is
    enforced in ``renew_package`` / capacity services.
    """
    if staff.get("role") != "reseller" or not staff.get("bot_user_id"):
        raise HTTPException(403, "این بخش فقط برای مالک فروشگاه است")
    owner_id = int(staff["bot_user_id"])
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == owner_id))
    owner = await session.get(BotUser, owner_id)
    if profile is None or owner is None:
        raise HTTPException(403, "این بخش فقط برای مالک فروشگاه است")
    return owner, profile


def _valid_id(value: int) -> int:
    if not 0 < int(value) <= _ID_MAX:
        raise ValueError("بسته نامعتبر است")
    return int(value)


def _valid_generation(value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > _ID_MAX:
        raise ValueError("صفحه قدیمی است؛ دوباره باز کنید")
    return int(value)


def _register_next_period(app, *, require_staff, get_db) -> None:
    @app.post(f"{PAGE}/next")
    async def my_subscription_next(
        plan_id: int = Form(...),
        generation: int = Form(...),
        amount: int = Form(...),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        _owner, profile = await shop_owner_context(session, staff)
        try:
            change = await schedule_package(
                session, profile=profile, plan_id=_valid_id(plan_id), generation=_valid_generation(int(generation)),
                agreed_amount=amount,
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return _back(err=user_safe_error(exc, fallback="انتخاب بسته ناموفق بود"))
        return _back(ok=f"«{change.to_name}» برای دورهٔ بعد انتخاب شد")

    @app.post(f"{PAGE}/next/cancel")
    async def my_subscription_next_cancel(
        change_id: int = Form(...),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        _owner, profile = await shop_owner_context(session, staff)
        try:
            await cancel_scheduled(session, profile=profile, change_id=_valid_id(change_id))
        except ValueError as exc:
            await rollback_quiet(session)
            return _back(err=user_safe_error(exc, fallback="لغو ناموفق بود"))
        return _back(ok="بستهٔ دورهٔ بعد لغو شد")


def register_reseller_subscription_pages(app, *, render, require_staff, get_db) -> None:
    _register_next_period(app, require_staff=require_staff, get_db=get_db)

    @app.get(PAGE, response_class=HTMLResponse)
    async def my_subscription(
        request: Request, staff: dict = Depends(require_staff), session: AsyncSession = Depends(get_db),
    ):
        if (share := await own_share(session, staff)) is not None:
            return render(request, "my_share.html", {"staff": staff, "share": share, "card": share_card(share)})
        owner, profile = await shop_owner_context(session, staff)
        ctx: dict = {
            "staff": staff,
            "wallet": int(owner.wallet_balance or 0),
            "overview": None,
            "unavailable": "",
            "extras": None,
            "flash_ok": request.query_params.get("ok"),
            "flash_err": request.query_params.get("err"),
        }
        try:
            overview = await package_overview(session, profile)
        except ValueError as exc:
            ctx["unavailable"] = user_safe_error(exc, fallback="اشتراک این فروشگاه در دسترس نیست")
            return render(request, "my_subscription.html", ctx)
        ctx["overview"] = overview
        ctx["card"] = package_card(overview, datetime.now(timezone.utc))
        current = overview.current
        if plan_allows_buy_extra(current):
            ctx["extras"] = {
                "gb_price": plan_extra_gb_price(current),
                "user_price": plan_extra_user_price(current),
                "gb_options": sorted(await active_amounts_for_plan(session, int(current.id), KIND_GB)),
                "user_options": sorted(
                    await active_amounts_for_plan(session, int(current.id), KIND_USERS)
                ),
            }
        return render(request, "my_subscription.html", ctx)

    @app.post(f"{PAGE}/renew")
    async def my_subscription_renew(
        plan_id: int = Form(...),
        generation: int = Form(...),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        owner, profile = await shop_owner_context(session, staff)
        try:
            result = await renew_package(
                session, owner=owner, profile=profile, plan_id=_valid_id(plan_id),
                generation=_valid_generation(int(generation)),
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return _back(err=user_safe_error(exc, fallback="تمدید ناموفق بود"))
        moved = f" — بستهٔ جدید: {result['plan_name']}" if result.get("changed") else ""
        warnings = "".join(f" ⚠️ {w}" for w in result.get("warnings") or [])
        return _back(ok=f"تمدید انجام شد{moved} — {renewal_effect(result)}{warnings}")

    @app.post(f"{PAGE}/upgrade")
    async def my_subscription_upgrade(
        plan_id: int = Form(...),
        generation: int = Form(...),
        way: str = Form(...),
        amount: int = Form(...),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        owner, profile = await shop_owner_context(session, staff)
        try:
            result = await upgrade_package(
                session, owner=owner, profile=profile, plan_id=_valid_id(plan_id),
                generation=_valid_generation(int(generation)), way=way, agreed_amount=amount,
            )
        except ValueError as exc:
            await rollback_quiet(session)
            return _back(err=user_safe_error(exc, fallback="ارتقا ناموفق بود"))
        warnings = "".join(f" ⚠️ {w}" for w in result.get("warnings") or [])
        return _back(ok=f"بستهٔ شما «{result['plan_name']}» شد — {renewal_effect(result)}{warnings}")

    @app.post(f"{PAGE}/extra")
    async def my_subscription_extra(
        kind: str = Form(...),
        amount: int = Form(...),
        generation: int = Form(...),
        staff: dict = Depends(require_staff),
        session: AsyncSession = Depends(get_db),
    ):
        owner, profile = await shop_owner_context(session, staff)
        current = await session.get(ResellerPlan, int(profile.plan_id)) if profile.plan_id else None
        if kind not in {"gb", "users"} or current is None:
            return _back(err="درخواست نامعتبر است")
        try:
            gen = _valid_generation(int(generation))
            if kind == "gb":
                await buy_extra_gb(
                    session, user=owner, profile=profile, plan=current, gb=int(amount), generation=gen,
                )
            else:
                await buy_extra_users(
                    session, user=owner, profile=profile, plan=current, count=int(amount), generation=gen,
                )
        except ValueError as exc:
            await rollback_quiet(session)
            return _back(err=user_safe_error(exc, fallback="خرید ناموفق بود"))
        return _back(ok="ظرفیت اضافه شد")
