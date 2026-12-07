"""Tell the platform owner when a reseller buys capacity or renews a package from them.

Wallet buys never create a shop-scoped order, so ``notify_new_subscription`` is never
called from checkout. These helpers send the same class of report (same notify pref) to
``ADMIN_IDS`` on the platform bot. Failures are logged and never undo a completed purchase.
"""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotUser, ResellerPlan
from app.services.formatting import format_toman
from app.services.notifications import _buyer_rows, _dispatch_dual_notify
from app.services.staff_notice_card import NoticeCard, NoticeRow
from app.services.staff_notice_buttons import reseller_card_markup

logger = logging.getLogger(__name__)

NOTIFY_KEY = "notify_new_subscription"


async def notify_owner_of_reseller_purchase(
    session: AsyncSession,
    *,
    buyer: BotUser,
    title: str,
    detail_rows: list[NoticeRow],
    amount: int,
    payment_label: str = "کیف پول",
) -> int:
    """Best-effort staff report to the platform owner; returns chats reached."""
    from app.bot import create_bot

    card = NoticeCard(title, [
        *_buyer_rows(buyer),
        NoticeRow("💰", "مبلغ", format_toman(int(amount or 0), get_settings().currency)),
        *detail_rows,
        NoticeRow("💳", "پرداخت", payment_label, verbatim=True),
        NoticeRow("📌", "وضعیت", "تحویل‌شده"),
    ])
    bot = create_bot()
    try:
        try:
            # Platform sale: never route to a shop bot / shop prefs.
            return await _dispatch_dual_notify(
                bot, session, NOTIFY_KEY, card.text(), shop=False, platform=True,
                markup=reseller_card_markup(buyer.id), rich=card.rich(),
            )
        except (TelegramAPIError, OSError, TimeoutError):
            logger.warning(
                "reseller purchase owner notify failed buyer=%s title=%s",
                getattr(buyer, "id", None),
                title,
                exc_info=True,
            )
            return 0
    finally:
        try:
            await bot.session.close()
        except Exception:
            logger.debug("reseller purchase notify: bot close failed", exc_info=True)


async def notify_capacity_wallet_purchase(
    session: AsyncSession,
    *,
    buyer: BotUser,
    amount: int,
    gb: int = 0,
    users: int = 0,
    pack_name: str | None = None,
) -> int:
    """Owner report after a wallet capacity / pack purchase."""
    details = [NoticeRow("📝", "بابت", "خرید ظرفیت نمایندگی")]
    if pack_name:
        details.append(NoticeRow("📦", "بسته", str(pack_name), verbatim=True))
    parts = [
        f"{int(gb)} گیگ حجم" if int(gb or 0) else "",
        f"{int(users)} کاربر" if int(users or 0) else "",
    ]
    joined = " و ".join(p for p in parts if p)
    if joined:
        details.append(NoticeRow("➕", "مقدار افزایش", joined))
    return await notify_owner_of_reseller_purchase(
        session,
        buyer=buyer,
        title="➕ خرید ظرفیت نمایندگی",
        detail_rows=details,
        amount=amount,
    )


async def notify_package_wallet_renew(
    session: AsyncSession,
    *,
    buyer: BotUser,
    amount: int,
    plan_name: str | None,
    changed: bool,
) -> int:
    """Owner report after a wallet renew / upgrade of the reseller's own package."""
    title = "🔄 ارتقا بسته نمایندگی" if changed else "🔄 تمدید بسته نمایندگی"
    details = [NoticeRow("📝", "بابت", "تمدید بسته نمایندگی")]
    if plan_name:
        details.append(NoticeRow("💎", "بسته", str(plan_name), verbatim=True))
    return await notify_owner_of_reseller_purchase(
        session,
        buyer=buyer,
        title=title,
        detail_rows=details,
        amount=amount,
    )


async def pack_name_for_offer_reason(session: AsyncSession, reason: str) -> str | None:
    """``reseller_addon:{pack_id}:…`` → pack display name; other reasons → None."""
    text = (reason or "").strip()
    if not text.startswith("reseller_addon:"):
        return None
    parts = text.split(":")
    if len(parts) < 2 or not parts[1].isdigit():
        return None
    pack = await session.get(ResellerPlan, int(parts[1]))
    return str(pack.name) if pack is not None else None
