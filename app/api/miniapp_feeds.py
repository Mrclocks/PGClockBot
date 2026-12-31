"""Mini App screen feeds: paged services, the plan catalog, wallet activity and ops.

Each screen loads only its own data, so a launch never reads the panel for every
service. The invariants of ``miniapp_pages`` hold here too: the caller is the
``BotUser`` from initData, services are scoped to that customer and the platform
shop, and the catalog is platform plans only.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import (
    _addons_allowed,
    _admin_ops_payload,
    _enrich_services,
    _no_store,
    _require_commerce,
    _reseller_ops_payload,
    _scope_ui,
)
from app.db.models import BotUser, Plan
from app.services.catalog_pricing import annotate_prices, displayed_quote
from app.services.custom_plan_offer import custom_plan_offers
from app.services.customer_orders import count_customer_orders
from app.services.plan_hwid import plan_hwid_value
from app.services.plan_start import start_applies
from app.services.dashboard_trend import today_summary
from app.services.db_safe import rollback_quiet
from app.services.miniapp_auth import load_mini_user, load_reseller_profile, resolve_mini_persona
from app.services.miniapp_shop import SHOP_OWNER_ONLY, MiniScope, is_shop_miniapp_owner, mini_scope
from app.services.miniapp_staff import mini_staff
from app.services.miniapp_staff_home import staff_desk_payload
from app.services.receipt_review import may_review_receipts
from app.services.service_controls import import_offered
from app.services.service_scope import SERVICE_SEARCH_MAX_LENGTH, page_customer_services
from app.services.staff_ticket_desk import has_staff_desk
from app.services.trial_offer import catalog_shows_trial
from app.services.users import get_all_settings, on
from app.services.wallet import list_activity

log = logging.getLogger(__name__)

# Each listed service costs one panel read, so a page stays small.
SERVICES_PAGE_DEFAULT = 6
SERVICES_PAGE_MAX = 10
ACTIVITY_DEFAULT = 20
ACTIVITY_MAX = 50
_ID_MAX = 2**31 - 1


async def catalog_plans_payload(
    session: AsyncSession, *, shop_id: int | None = None, customer_id: int | None = None
) -> dict:
    """Active plans of this Mini App's shop with their displayed quote; its trial is first when ``customer_id`` may see it.

    ``shop_id`` None is the platform catalog; a shop sees only the plans it sells.
    ``custom_plans`` lists the custom plans on sale (the shop's, then each category's) with their ranges.
    """
    ui = await get_all_settings(session, reseller_id=shop_id)
    owner = Plan.owner_reseller_id.is_(None) if shop_id is None else Plan.owner_reseller_id == int(shop_id)
    platform = (Plan.is_active.is_(True), owner)
    trial = None
    if customer_id is not None and await catalog_shows_trial(session, ui, customer_id):
        trial = await session.scalar(
            select(Plan).where(*platform, Plan.is_trial.is_(True)).order_by(Plan.id).limit(1)
        )
    plans = list(
        await session.scalars(
            select(Plan)
            .where(*platform, Plan.is_trial.is_(False))
            .order_by(Plan.sort_order, Plan.id)
        )
    )
    await annotate_prices(session, plans, shop_id=shop_id)
    return {
        "wallet_pay_enabled": on(ui.get("pay_wallet_enabled")),
        "plans": [catalog_plan_row(p) for p in (([trial] if trial else []) + plans)],
        "custom_plans": await custom_plan_offers(session, ui, shop_id=shop_id),
    }


def catalog_plan_row(plan: Plan) -> dict:
    """One plan as the Mini App lists it: name, displayed quote, length, volume, devices and start."""
    return {
        "id": plan.id,
        "name": plan.name,
        "description": plan.description or "",
        **displayed_quote(plan).payload(),
        "days": plan.duration_days,
        "gb": plan.data_limit_gb,
        # Device limit: null when the plan leaves it to the panel, 0 for unlimited devices.
        "devices": plan_hwid_value(plan),
        # The period starts at the first connection instead of at purchase.
        "starts_on_connect": start_applies(plan),
        "is_trial": bool(plan.is_trial),
    }


async def _ops_extras(session: AsyncSession, user: BotUser, scope: MiniScope, *, shop_id: int | None, has_panel: bool) -> dict:
    """Today's sales, the waiting work and the web pages of this desk's shop, and whether tickets are answered here."""
    desk = await staff_desk_payload(session, await mini_staff(session, user, scope), has_panel=has_panel)
    return {
        "today": await today_summary(session, reseller_id=shop_id),
        "can_tickets": await has_staff_desk(session, user, shop_scope_id=scope.shop_id),
        **desk,
    }


def _activity_row(line) -> dict:
    created = line.created_at
    if isinstance(created, datetime):
        created = (created if created.tzinfo else created.replace(tzinfo=timezone.utc)).isoformat()
    else:
        created = None
    return {"amount": int(line.amount), "reason": line.reason or "", "created_at": created}


def register_miniapp_feeds(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/services")
    async def mini_services(
        request: Request,
        before_id: int | None = Query(None, ge=1, le=_ID_MAX),
        limit: int = Query(SERVICES_PAGE_DEFAULT, ge=1, le=SERVICES_PAGE_MAX),
        q: str | None = Query(None, max_length=SERVICE_SEARCH_MAX_LENGTH),
        session: AsyncSession = Depends(get_db),
    ):
        user = await load_mini_user(session, request)
        _require_commerce(user)
        services, has_more = await page_customer_services(
            session, int(user.id), mini_scope(request).shop_id, limit=limit, before_id=before_id, text=q
        )
        rows = await _enrich_services(services, session=session)
        for row, svc in zip(rows, services, strict=True):
            row["addons_allowed"] = _addons_allowed(user, svc)
        payload = {"items": rows, "next_before_id": int(services[-1].id) if has_more and services else None}
        if before_id is None:
            # The «افزودن سرویس قبلی» button sits above the first page only.
            payload["can_import"] = import_offered(await _scope_ui(session, request))
        return _no_store(payload)

    @app.get("/api/mini/plans")
    async def mini_plans(request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        _require_commerce(user)
        return _no_store(
            await catalog_plans_payload(session, shop_id=mini_scope(request).shop_id, customer_id=int(user.id))
        )

    @app.get("/api/mini/activity")
    async def mini_activity(
        request: Request,
        limit: int = Query(ACTIVITY_DEFAULT, ge=1, le=ACTIVITY_MAX),
        session: AsyncSession = Depends(get_db),
    ):
        user = await load_mini_user(session, request)
        _require_commerce(user)
        shop_id = mini_scope(request).shop_id
        try:
            lines = await list_activity(session, int(user.id), limit=limit, shop_id=shop_id)
            orders = await count_customer_orders(session, int(user.id), shop_id=shop_id)
        except SQLAlchemyError:
            await rollback_quiet(session)
            log.exception("miniapp activity failed user=%s", user.id)
            raise HTTPException(503, "دریافت تراکنش‌ها ناموفق بود؛ دوباره تلاش کنید") from None
        return _no_store({"items": [_activity_row(line) for line in lines], "orders_count": orders})

    @app.get("/api/mini/ops")
    async def mini_ops(request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        scope = mini_scope(request)
        # Shop Mini App: only that shop's owner, never platform-admin ops, never another
        # reseller's stats while the wallet/catalog context is this shop.
        if scope.is_shop:
            if not is_shop_miniapp_owner(scope, user):
                raise HTTPException(403, SHOP_OWNER_ONLY)
            profile = await load_reseller_profile(session, user)
            if profile is None or not profile.is_active or int(profile.user_id) != int(scope.shop_id):
                raise HTTPException(403, SHOP_OWNER_ONLY)
            payload = await _reseller_ops_payload(session, profile, user=user)
            can_review = await may_review_receipts(session, user, shop_scope_id=int(scope.shop_id))
            extras = await _ops_extras(session, user, scope, shop_id=int(scope.shop_id), has_panel=bool(payload["panel_base"]))
            return _no_store({**payload, "can_review": can_review, **extras})
        persona = resolve_mini_persona(user)
        if persona == "admin":
            payload, shop_id = await _admin_ops_payload(session), None
        elif persona == "reseller":
            profile = await load_reseller_profile(session, user)
            payload = await _reseller_ops_payload(session, profile, user=user)
            shop_id = int(user.id)  # a reseller's shop is keyed by their own account
        else:
            raise HTTPException(403, "این بخش برای حساب شما فعال نیست")
        extras = await _ops_extras(session, user, scope, shop_id=shop_id, has_panel=bool(payload["panel_base"]))
        return _no_store({**payload, "can_review": await may_review_receipts(session, user), **extras})
