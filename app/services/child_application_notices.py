"""Telegram messages about requests to a shop: to its representative what waits, to the buyer how it ended.

Everything is sent after the change is saved; a Telegram that does not answer never undoes or refuses it.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotUser, Order, ResellerApplication, ResellerApplicationStatus, ResellerProfile
from app.services.billing_alerts import notify_shop
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_number, format_toman
from app.services.notice_links import notice_markup
from app.services.notifications import child_request_rows
from app.services.payer_notify import notify_payer
from app.services.representative_child_renewal import Renewed
from app.services.representative_login import card_for, login_lines
from app.services.resellers import RENEWAL_APPLICATION
from app.services.staff_notice_card import NoticeCard, NoticeRow, customer_rows
from app.services.support_button import support_markup

logger = logging.getLogger(__name__)

OPEN_CALLBACK = "srq:v:"
WAITING_NEW, WAITING_RENEWAL = "🤝 درخواست پنل فروش", "🔄 درخواست تمدید پنل فروش"
MADE_ALONE = "🤝 زیرمجموعهٔ تازه ساخته شد"
RENEWED_ALONE = "🔄 زیرمجموعه تمدید شد"
CREATED_TITLE = "✅ پنل فروش شما فعال شد"
CREATED_NOTE = "این رمز فقط همین‌جا نشان داده می‌شود؛ ذخیره‌اش کنید و بعد پیام را پاک کنید."
# Queued instead of the login when the first send fails: the queue keeps plain text, never a password.
CREATED_RETRY = "پنل فروش شما فعال شد، ولی اطلاعات ورود ارسال نشد. برای گرفتن رمز تازه به پشتیبانی پیام بدهید."
RENEWED_TITLE, REJECTED_TITLE = "✅ پنل فروش شما تمدید شد", "❌ درخواست شما پذیرفته نشد"
REJECTED_TEXT = "درخواست #{number} پذیرفته نشد. در صورت نیاز به پشتیبانی پیام بدهید."


PAID_WAITING = "✅ پرداخت ثبت شد.\nدرخواست #{number} برای تأیید فرستاده شد و نتیجه همین‌جا برایتان می‌آید."
PAID_DONE = "✅ پرداخت ثبت شد و درخواست #{number} انجام شد."


async def paid_text(session: AsyncSession, order: Order) -> str:
    """What the buyer reads right after paying; the login or the new end comes in a message of its own."""
    app = await session.scalar(select(ResellerApplication).where(
        ResellerApplication.order_id == int(order.id), ResellerApplication.shop_id == order.reseller_id
    ).execution_options(populate_existing=True))
    number = int(app.id) if app is not None else int(order.id)
    is_done = app is not None and app.status == ResellerApplicationStatus.APPROVED.value
    return (PAID_DONE if is_done else PAID_WAITING).format(number=number)


def _best_effort(send: Callable[..., Awaitable[None]]) -> Callable[..., Awaitable[None]]:
    @wraps(send)
    async def guarded(session: AsyncSession, *args: Any) -> None:
        try:
            await send(session, *args)
        except Exception:
            logger.warning("sub-representative request notice failed: %s", send.__name__, exc_info=True)
            await rollback_quiet(session)

    return guarded


async def _shop(session: AsyncSession, shop_id: int | None) -> ResellerProfile | None:
    return await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == int(shop_id or 0)))


async def _tell_shop(session: AsyncSession, app: ResellerApplication, title: str, *, notes: list[str], button: bool) -> None:
    profile = await _shop(session, app.shop_id)
    if profile is None:
        return
    order = await session.get(Order, app.order_id) if app.order_id else None
    rows = [NoticeRow("🔢", "درخواست", f"#{app.id}"), *customer_rows(await session.get(BotUser, app.user_id))]
    if order is not None:
        rows.append(NoticeRow("💰", "مبلغ", format_toman(int(order.amount or 0), get_settings().currency)))
    markup = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="بررسی درخواست", callback_data=f"{OPEN_CALLBACK}{int(app.id)}")]
    ]) if button else None
    await notify_shop(
        session, profile, NoticeCard(title, [*rows, *child_request_rows(app)], notes=notes), markup=notice_markup(markup)
    )


@_best_effort
async def tell_shop_waiting(session: AsyncSession, application_id: int) -> None:
    """The representative has something to decide, with why it did not go through by itself."""
    app = await session.get(ResellerApplication, application_id, populate_existing=True)
    if app is None:
        return
    notes = [f"⚠️ {html.escape(app.last_error)}"] if app.last_error else []
    title = WAITING_RENEWAL if app.kind == RENEWAL_APPLICATION else WAITING_NEW
    await _tell_shop(session, app, title, notes=[*notes, "🕓 منتظر تأیید شما"], button=True)


@_best_effort
async def tell_created(session: AsyncSession, app: ResellerApplication, login: tuple[str, str]) -> None:
    """The buyer's login, once, and a line to the representative when nobody had to approve it."""
    lines = [*login_lines(await card_for(session, await _shop(session, app.user_id), login)), "", CREATED_NOTE]
    await notify_payer(
        session, int(app.user_id), title=CREATED_TITLE, body="\n".join(lines), shop_id=int(app.shop_id or 0) or None,
        retry_body=CREATED_RETRY,
    )
    if app.reviewed_by is None:
        await _tell_shop(session, app, MADE_ALONE, notes=[], button=False)


@_best_effort
async def tell_renewed(session: AsyncSession, app: ResellerApplication, done: Renewed) -> None:
    """The buyer's new end, and a line to the representative when nobody had to approve it."""
    lines = [f"📊 حجم: {format_number(done.share.gb)} گیگ"]
    if done.ends_at is not None:
        lines.append(f"📅 پایان: {format_date(done.ends_at, with_time=True)}")
    await notify_payer(
        session, int(app.user_id), title=RENEWED_TITLE, body="\n".join(lines), shop_id=int(app.shop_id or 0) or None
    )
    if app.reviewed_by is None:
        await _tell_shop(session, app, RENEWED_ALONE, notes=[], button=False)


@_best_effort
async def tell_rejected(session: AsyncSession, app: ResellerApplication, refunded: int) -> None:
    body = REJECTED_TEXT.format(number=int(app.id))
    if refunded:
        body += f"\n💰 {format_toman(refunded, get_settings().currency)} به کیف پول شما برگشت."
    await notify_payer(
        session, int(app.user_id), title=REJECTED_TITLE, body=body, shop_id=int(app.shop_id or 0) or None,
        reply_markup=support_markup(),
    )
