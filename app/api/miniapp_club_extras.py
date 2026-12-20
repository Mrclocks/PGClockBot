"""Mini App: the lucky wheel, the customer's cashback and the published connection status.

Thin routes over ``lucky_wheel``, ``cashback_customer`` and ``connection_status``. The customer comes
from initData; ``load_mini_user`` has set the shop of this Mini App, which those services read, so a
shop's Mini App reaches only that shop's wheel, offers and servers.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.miniapp_pages import _no_store, _require_commerce, _require_commerce_ready
from app.db.models import LuckyWheelPrize
from app.services.cashback_customer import CashbackOffer, customer_cashback
from app.services.connection_status import PublicConnectionStatus, public_connection_page
from app.services.connection_status_texts import PLAIN_STATUS_LABELS
from app.services.db_safe import rollback_quiet
from app.services.lucky_wheel import (
    PRIZE_TYPE_LABELS,
    SpinResult,
    WheelStatus,
    get_user_wheel_status,
    list_active_pool,
    next_spin_key,
    shop_prize_scope,
    spin,
)
from app.services.miniapp_auth import load_mini_user
from app.services.miniapp_shop import mini_scope
from app.services.redact import user_safe_error

logger = logging.getLogger(__name__)

_ID_MAX = 2**31 - 1
PRIZE_LIST_LIMIT = 12
# Segments a drawn wheel can show legibly on a phone; a larger pool falls back to the prize list.
WHEEL_SEGMENT_LIMIT = 16
SPIN_FAILED = "چرخش انجام نشد؛ دوباره تلاش کنید"
STATUS_UNAVAILABLE = "وضعیت سرورها الان در دسترس نیست؛ کمی بعد دوباره امتحان کنید"


def _wheel_row(status: WheelStatus) -> dict:
    return {
        "enabled": status.enabled,
        "can_spin": status.can_spin,
        "block_reason": status.block_reason or "",
        "spin_cost": status.spin_cost,
        "free_spins_left": status.free_spins_left,
        "points": status.points_balance,
        "spins_today": status.spins_today,
        "daily_limit": status.daily_limit,
        "min_wallet": status.min_wallet,
        "wallet": status.wallet_balance,
    }


def _segments(pool: list[LuckyWheelPrize]) -> list[dict]:
    """The wheel's segments in prize order; empty when the pool is too large to draw."""
    if len(pool) > WHEEL_SEGMENT_LIMIT:
        return []
    return [{"id": int(p.id), "label": p.label, "empty": p.prize_type == "none"} for p in pool]


def _spin_row(result: SpinResult) -> dict:
    won = result.prize_type != "none"
    return {
        "prize_id": result.prize_id,
        "prize_label": result.prize_label,
        "prize_type": result.prize_type,
        "type_label": PRIZE_TYPE_LABELS.get(result.prize_type, ""),
        "prize_value": result.prize_value if won else 0,
        "won": won,
        "used_free_spin": result.used_free_spin,
        "cost_points": result.cost_points,
        "discount_code": result.discount_code or "",
        "replayed": result.replayed,
        "gift": result.gift_id is not None,
        "gift_id": result.gift_id,
    }


def _offer_row(offer: CashbackOffer) -> dict:
    return {
        "name": offer.name,
        "percent": offer.percent,
        "fixed_amount": offer.fixed_amount,
        "max_per_order": offer.max_per_order,
        "min_order_amount": offer.min_order_amount,
        "events": list(offer.events),
        "first_purchase_only": offer.first_purchase_only,
        "ends_at": offer.ends_at.isoformat() if offer.ends_at else None,
        "gift": offer.gift,
    }


def _server_row(entry: PublicConnectionStatus) -> dict:
    return {
        "name": entry.public_name,
        "status": entry.status.value,
        "label": PLAIN_STATUS_LABELS.get(entry.status, ""),
        "checked_at": entry.checked_at.isoformat() if entry.checked_at else None,
        "stale": entry.is_catalog_stale,
    }


def register_miniapp_club_extras(app: FastAPI, *, get_db) -> None:
    @app.get("/api/mini/club/wheel")
    async def mini_wheel(request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        status = await get_user_wheel_status(session, user)
        pool = await list_active_pool(session, reseller_id=shop_prize_scope(user)) if status.enabled else []
        body = {
            "wheel": _wheel_row(status),
            "prizes": [p.label for p in pool[:PRIZE_LIST_LIMIT]],
            "segments": _segments(pool),
        }
        # Reading the status may create the customer's counters; a spin creates them for real.
        await session.rollback()
        return _no_store(body)

    @app.post("/api/mini/club/wheel/spin")
    async def mini_wheel_spin(request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        await _require_commerce_ready(session, user)
        user_id = int(user.id)
        key = await next_spin_key(session, user_id)
        try:
            result = await spin(session, user, idempotency_key=key)
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, user_safe_error(exc, fallback=SPIN_FAILED)) from None
        except Exception:
            # The key makes a retry safe: an applied spin is found again and never repeated.
            logger.warning("mini app wheel spin failed user=%s", user_id, exc_info=True)
            await rollback_quiet(session)
            raise HTTPException(500, SPIN_FAILED) from None
        status = await get_user_wheel_status(session, user)
        await session.rollback()
        return _no_store({"result": _spin_row(result), "wheel": _wheel_row(status)})

    @app.get("/api/mini/cashback")
    async def mini_cashback(request: Request, session: AsyncSession = Depends(get_db)):
        user = await load_mini_user(session, request)
        _require_commerce(user)
        data = await customer_cashback(session, int(user.id), shop_id=mini_scope(request).shop_id)
        return _no_store({
            "enabled": data.enabled,
            "offers": [_offer_row(o) for o in data.offers],
            "pending": [
                {"amount": p.amount, "available_at": p.available_at.isoformat() if p.available_at else None, "label": p.label}
                for p in data.pending
            ],
            "pending_total": data.pending_total,
        })

    @app.get("/api/mini/connection-status")
    async def mini_connection_status(
        request: Request, after: int = Query(0, ge=0, le=_ID_MAX), session: AsyncSession = Depends(get_db),
    ):
        user = await load_mini_user(session, request)
        _require_commerce(user)
        try:
            page = await public_connection_page(session, now=datetime.now(timezone.utc), after_id=after)
        except ValueError as exc:
            await rollback_quiet(session)
            raise HTTPException(400, user_safe_error(exc)) from None
        except Exception:
            # Snapshots are read only; a failure here never touches a probe or the panel.
            logger.warning("mini app connection status failed", exc_info=True)
            await rollback_quiet(session)
            raise HTTPException(503, STATUS_UNAVAILABLE) from None
        return _no_store({"servers": [_server_row(e) for e in page.entries], "next_after": page.next_id})
