"""Mini App «سرویس اضطراری»: what the sheet offers for a service, and the request itself.

The service must be the Mini App user's and sold by this Mini App's shop; every rule, the claim and the
panel call live in ``service_emergency``, the same as in the bot. Staff are alerted through the desk's bot.
"""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramAPIError
from fastapi import Depends, FastAPI, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store, _owned_service_or_404, _require_commerce_ready, _scope_ui
from app.db.models import UserService
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope
from app.services.emergency_notices import remove_staff_cards
from app.services.notifications import notify_service_emergency
from app.services.reseller_bots import ShopBotUnavailable, open_notify_bot_for_user
from app.services.service_emergency import STATUS_APPLIED, EmergencyError, desk_policy, request_emergency, shows_button

logger = logging.getLogger(__name__)


def register_miniapp_emergency(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/service/{service_id}/emergency")
    async def mini_emergency_offer(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        shop_id = mini_scope(request).shop_id
        svc = await _owned_service_or_404(session, await session.get(UserService, service_id), user, shop_id=shop_id)
        policy = await desk_policy(session, await _scope_ui(session, request), shop_id)
        if not await shows_button(session, svc, policy):
            return _no_store({"offered": False})
        return _no_store({"offered": True, "gb": policy.gb, "hours": policy.hours, "cooldown_days": policy.cooldown_days,
                          "price": policy.price})

    @app.post("/api/mini/service/{service_id}/emergency")
    async def mini_emergency_request(service_id: int, request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        shop_id = mini_scope(request).shop_id
        await _owned_service_or_404(session, await session.get(UserService, service_id), user, shop_id=shop_id)
        try:
            row = await request_emergency(session, user, service_id, shop_id=shop_id, ui=await _scope_ui(session, request))
        except EmergencyError as exc:
            raise HTTPException(400, str(exc)) from None
        if row.status != STATUS_APPLIED:
            await _alert_staff(session, user, row)
        return _no_store({"status": row.status, "gb": row.gb, "hours": row.hours})


async def _alert_staff(session: AsyncSession, user, row) -> None:
    """Best effort: the request is saved and listed on the web page; only the alert can be lost."""
    try:
        bot, should_close = await open_notify_bot_for_user(session, user, shop_id=row.shop_id)
    except ShopBotUnavailable:
        logger.warning("emergency alert skipped: shop bot unavailable shop=%s", row.shop_id)
        return
    try:
        await notify_service_emergency(bot, session, row)
        # An admin may have decided while the alert was still going out to the others.
        await session.refresh(row)
        await remove_staff_cards(session, row, bot=bot)
    except (TelegramAPIError, OSError):
        logger.warning("emergency staff alert failed request=%s", row.id, exc_info=True)
    finally:
        if should_close:
            await bot.session.close()
