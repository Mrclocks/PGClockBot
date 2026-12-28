"""Telegram notices to a sub-representative about what its parent (or the owner) changed for it.

Sent after the change is saved: a Telegram that does not answer never undoes or refuses a change.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ResellerProfile
from app.services.billing_alerts import notify_shop
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_number
from app.services.representative_groups import GroupsChanged
from app.services.representative_shares import Share
from app.services.staff_notice_card import NoticeCard, NoticeRow

logger = logging.getLogger(__name__)

NO_OWN_END = "تا پایان اشتراک نمایندهٔ بالادست"
BROKEN_PLANS = "{count} پلن فعال شما به گروه دیگری وصل است و خرید تازه از آن تحویل نمی‌شود؛ گروهش را عوض کنید."
PERMISSIONS_NOTE = "بخش‌های پنل و ربات از همین حالا طبق آن باز و بسته است."
OFF_NOTE = "فروش و ورود شما بسته شد. سرویس مشتریان وصل می‌ماند."
ON_NOTE = "فروش و ورود شما باز شد. اگر رمز کار نکرد، رمز تازه را از نمایندهٔ بالادست بگیرید."
LOGIN_NOTE = "رمز قبلی کار نمی‌کند؛ رمز تازه را از نمایندهٔ بالادست بگیرید."


async def _tell(session: AsyncSession, shop_id: int, title: str, rows: Sequence[NoticeRow] = (), note: str = "") -> None:
    try:
        profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id)))
        if profile is not None:
            await notify_shop(session, profile, NoticeCard(title, list(rows), notes=[note] if note else []))
    except Exception:
        logger.warning("change notice failed shop=%s", shop_id, exc_info=True)
        await rollback_quiet(session)


async def tell_share(session: AsyncSession, shop_id: int, share: Share) -> None:
    await _tell(session, shop_id, "📦 حجم شما تغییر کرد", [
        NoticeRow("📊", "حجم", f"{format_number(share.gb)} گیگ" if share.gb else "نامحدود"),
        NoticeRow("👥", "سقف کاربر", format_number(share.users) if share.users else "نامحدود"),
    ])


async def tell_renewed(
    session: AsyncSession, shop_id: int, *, package: str, share: Share, ends_at: datetime | None
) -> None:
    end = format_date(ends_at, with_time=True) if ends_at else NO_OWN_END
    await _tell(session, shop_id, "✅ نمایندگی شما تمدید شد", [
        NoticeRow("🧾", "پلن", package, verbatim=True),
        NoticeRow("📊", "حجم", f"{format_number(share.gb)} گیگ"),
        NoticeRow("📅", "پایان", end, ltr=ends_at is not None),
    ])


async def tell_end(session: AsyncSession, shop_id: int, ends_at: datetime | None) -> None:
    end = format_date(ends_at, with_time=True) if ends_at else NO_OWN_END
    await _tell(session, shop_id, "⏳ زمان شما تغییر کرد", [NoticeRow("📅", "پایان", end, ltr=ends_at is not None)])


async def tell_groups(session: AsyncSession, shop_id: int, done: GroupsChanged) -> None:
    note = BROKEN_PLANS.format(count=format_number(done.broken_plans)) if done.broken_plans else ""
    await _tell(session, shop_id, "🧩 گروه‌های شما تغییر کرد", [NoticeRow("🧩", "گروه‌ها", done.names, verbatim=True)], note)


async def tell_permissions(session: AsyncSession, shop_id: int) -> None:
    await _tell(session, shop_id, "🛡 دسترسی‌های شما تغییر کرد", note=PERMISSIONS_NOTE)


async def tell_switched(session: AsyncSession, shop_id: int, *, on: bool) -> None:
    title, note = ("✅ نمایندگی شما فعال شد", ON_NOTE) if on else ("⛔ نمایندگی شما غیرفعال شد", OFF_NOTE)
    await _tell(session, shop_id, title, note=note)


async def tell_new_login(session: AsyncSession, shop_id: int) -> None:
    await _tell(session, shop_id, "🔑 رمز ورود شما عوض شد", note=LOGIN_NOTE)
