"""Tell a shop's staff that its panel account makes sales fail.

The buyer only reads «فعلاً موجود نیست». A refusal is noted when it happens, without sending anything
from the purchase itself; the panel alert job then announces each reason at most once a day.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import PanelAlertState
from app.services.panel_alert_notifications import KEY_CAPACITY, Signal, scope_key
from app.services.pg_quota import QuotaRefusal

logger = logging.getLogger(__name__)

ALERT_PREFIX = "sale_refused:"
# A reason is announced again after this long, and only if a sale was refused again.
ANNOUNCE_EVERY = timedelta(days=1)
# An older refusal says nothing about the shop now; long enough for several runs of the job.
FRESH_FOR = timedelta(hours=1)
# Buyers may tap many times; the state is written at most this often.
NOTE_EVERY = timedelta(minutes=5)
SIGNAL_BATCH = 100

TITLE = "یک فروش در فروشگاه شما انجام نشد"
BUYER_LINE = "مشتری فقط «فعلاً موجود نیست» می‌بیند و پولی از او کم نشده است."
_REASONS: dict[QuotaRefusal, str] = {
    QuotaRefusal.DISABLED: "حساب پنل فروشگاه غیرفعال است. با ادمین اصلی تماس بگیرید.",
    QuotaRefusal.LIMITED: "حساب پنل فروشگاه محدود شده است؛ معمولاً حجم آن تمام شده. سهمیه را در وب‌پنل ← خانه ببینید.",
    QuotaRefusal.USERS_FULL: "ظرفیت ساخت کاربر فروشگاه پر است. کاربرهای بی‌استفاده را حذف کنید یا سقف را بالا ببرید.",
    QuotaRefusal.NOT_LINKED: "فروشگاه ادمین پنل ندارد. با ادمین اصلی تماس بگیرید.",
    QuotaRefusal.USER_BOUNDS: "حجم یا مدت پلنی که مشتری خواست، بیرون از محدودهٔ مجاز نقش فروشگاه در پنل است. پلن‌ها را بررسی کنید.",
    QuotaRefusal.OTHER: "پنل با تنظیمات فعلی این فروش را نمی‌پذیرد. نقش فروشگاه و پلن‌ها را بررسی کنید.",
}


def _alert(refusal: QuotaRefusal) -> str:
    return f"{ALERT_PREFIX}{refusal.value}"


async def note_refused_sale(session: AsyncSession, shop_id: int, refusal: QuotaRefusal) -> None:
    """Remember a refusal for the alert job. It never raises: the buyer's answer does not depend on it.

    It writes through its own session, because the refused purchase is rolled back.
    """
    now = datetime.now(timezone.utc)
    seen = PanelAlertState.checked_at
    statement = insert(PanelAlertState).values(scope_key=scope_key(shop_id), alert=_alert(refusal), checked_at=now)
    try:
        async with async_sessionmaker(session.bind)() as own:
            await own.execute(statement.on_conflict_do_update(
                index_elements=["scope_key", "alert"], set_={"checked_at": now},
                where=or_(seen.is_(None), seen < now - NOTE_EVERY),
            ))
            await own.commit()
    except SQLAlchemyError:
        logger.warning("refused sale not noted shop=%s reason=%s", shop_id, refusal.value, exc_info=True)


async def refused_sale_signals(session: AsyncSession, *, now: datetime | None = None) -> list[Signal]:
    """The reasons that refused a sale lately and were not announced within ``ANNOUNCE_EVERY``."""
    now = now or datetime.now(timezone.utc)
    refusals = {_alert(refusal): refusal for refusal in _REASONS}
    seen, told = PanelAlertState.checked_at, PanelAlertState.notified_at
    rows = await session.execute(
        select(PanelAlertState.scope_key, PanelAlertState.alert, seen)
        .where(
            PanelAlertState.alert.in_(refusals), seen > now - FRESH_FOR,
            or_(told.is_(None), told <= now - ANNOUNCE_EVERY), seen > func.coalesce(told, seen - FRESH_FOR),
        )
        .order_by(seen).limit(SIGNAL_BATCH)
    )
    return [
        Signal(
            shop_id=int(scope.split(":", 1)[1]), alert=alert, notify_key=KEY_CAPACITY, count=1,
            text=f"⛔️ <b>{TITLE}</b>\n{_REASONS[refusals[alert]]}\n{BUYER_LINE}", path="/home",
            # Another refusal is another occurrence; ``min_interval`` spaces them out.
            fingerprint=refused_at.astimezone(timezone.utc).isoformat(), min_interval=ANNOUNCE_EVERY,
        )
        for scope, alert, refused_at in rows
    ]
