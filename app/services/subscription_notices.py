"""Telegram notices about a representative's subscription ending: to its shop, its owner and its sub-shops."""

from __future__ import annotations

import html
import logging
from collections.abc import Sequence

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.config import get_settings
from app.db.models import BotUser, OrgPrincipal, PackageChange, PgAdminSubscription, ResellerPlan, ResellerProfile
from app.services.billing_alerts import CHILD_LABEL, notify_shop, notify_shop_owner, reseller_row
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits
from app.services.org_principals import DEPTH_TWO, STATUS_ACTIVE
from app.services.package_changes import DONE, open_change
from app.services.pg_admin_subscription import compute_renew_invoice
from app.services.representative_parent_state import GRACE
from app.services.staff_notice_card import NoticeCard, NoticeRow

logger = logging.getLogger(__name__)

RENEW_SCREEN_CALLBACK = "nv:res:ra:res_renew"
# One parent's sub-shops told in one run; a parent has a handful, this only bounds the query.
CHILD_SHOPS_LIMIT = 200

WARNING_TITLE = "⏰ اشتراک نمایندگی شما رو به پایان است"
WARNING_NOTE = "با رسیدن این تاریخ، سرویس مشتریان شما قطع و پنل شما بسته می‌شود؛ پیش از آن تمدید کنید."
NEXT_PACKAGE_RETRY = "تا یک روز، هر ساعت دوباره امتحان می‌شود. برای باز شدن فوری، خودتان تمدید کنید."
NEXT_PACKAGE_OFF = "پلن «{name}» که برای دورهٔ بعد انتخاب کرده بودید دیگر فروخته نمی‌شود؛ پیش از این تاریخ تمدید کنید یا پلن دیگری انتخاب کنید."
EXPIRED_TITLE = "⛔ اشتراک نمایندگی شما تمام شد"
EXPIRED_NOTE = "سرویس مشتریان و پنل شما بسته شد. با تمدید، همه‌چیز خودکار برمی‌گردد."
# A sub-representative buys no package: only its representative can give it more time.
SHARE_WARNING_NOTE = (
    f"با رسیدن این تاریخ فروش جدید شما بسته می‌شود و {GRACE.days} روز بعد سرویس مشتریان شما قطع می‌شود؛ "
    "برای زمان بیشتر با نمایندهٔ بالادست هماهنگ کنید."
)
SHARE_ENDED_NOTE = (
    f"فروش جدید شما بسته شد و {GRACE.days} روز بعد سرویس مشتریان شما قطع می‌شود؛ "
    "با زمان تازه از نمایندهٔ بالادست، همه‌چیز خودکار برمی‌گردد."
)
SHARE_PARENT_NOTE = "برای زمان بیشتر، کارت او را در «زیرمجموعه‌ها» باز کنید."


def _money(amount: int) -> str:
    return format_toman(int(amount or 0), get_settings().currency)


def renew_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔄 تمدید اشتراک", callback_data=RENEW_SCREEN_CALLBACK)]]
    )


def _end_rows(sub: PgAdminSubscription) -> list[NoticeRow]:
    if sub.expires_at is None:
        return []
    return [NoticeRow("📅", "پایان اشتراک", format_date(sub.expires_at, with_time=True), ltr=True)]


async def _profile_of(session: AsyncSession, sub: PgAdminSubscription) -> ResellerProfile | None:
    return await session.scalar(select(ResellerProfile).where(ResellerProfile.pg_admin_username == sub.pg_username))


async def child_shop_profiles(session: AsyncSession, parent_profile_id: int) -> Sequence[ResellerProfile]:
    """Shops of the active sub-representatives that stop with this representative.

    One from before shares existed keeps working without its parent, so it is not told otherwise.
    """
    child, parent = aliased(OrgPrincipal), aliased(OrgPrincipal)
    return (
        await session.scalars(
            select(ResellerProfile)
            .join(child, child.reseller_profile_id == ResellerProfile.id)
            .join(parent, parent.id == child.parent_id)
            .where(
                parent.reseller_profile_id == int(parent_profile_id),
                child.depth == DEPTH_TWO,
                child.status == STATUS_ACTIVE,
                ResellerProfile.shares_parent_package.is_(True),
            )
            .order_by(ResellerProfile.id)
            .limit(CHILD_SHOPS_LIMIT)
        )
    ).all()


async def _tell_children(session: AsyncSession, profile: ResellerProfile, card: NoticeCard) -> None:
    for child in await child_shop_profiles(session, int(profile.id)):
        try:
            await notify_shop(session, child, card)
        except Exception:
            # One unreachable sub-shop must not keep the others from hearing it.
            logger.warning("sub-shop subscription notice failed shop=%s", child.user_id, exc_info=True)
            await rollback_quiet(session)


async def _notify_share_end(
    session: AsyncSession, profile: ResellerProfile, sub: PgAdminSubscription, *, title: str, note: str, parent_title: str
) -> None:
    """The own end of a sub-representative: told to it and to its representative."""
    rows = _end_rows(sub)
    await notify_shop(session, profile, NoticeCard(title, rows, notes=[to_fa_digits(note)]))
    await notify_shop_owner(
        session, profile, NoticeCard(parent_title, [reseller_row(profile, CHILD_LABEL), *rows], notes=[SHARE_PARENT_NOTE])
    )


async def _next_package_note(session: AsyncSession, sub: PgAdminSubscription, profile: ResellerProfile) -> str | None:
    """What starts by itself at the end of the period, and what the wallet lacks for it."""
    change = await open_change(session, sub)
    if change is None:
        return None
    owner = await session.get(BotUser, int(profile.user_id))
    target = await session.get(ResellerPlan, int(change.to_plan_id)) if change.to_plan_id else None
    name = html.escape(change.to_name, quote=False)
    if target is None or not target.is_active:
        return NEXT_PACKAGE_OFF.format(name=name)
    amount = int(compute_renew_invoice(target, sub, moving=True)["total"])
    short = amount - int(owner.wallet_balance or 0) if owner is not None else 0
    text = f"با رسیدن این تاریخ، پلن «{name}» با {_money(amount)} از کیف پول شروع می‌شود."
    if short > 0:
        text += f" کیف پول شما {_money(short)} کم دارد؛ پیش از آن شارژ کنید، وگرنه سرویس مشتریان قطع می‌شود."
    return to_fa_digits(text)


async def notify_next_package(session: AsyncSession, change_id: int) -> None:
    """Tell the shop that the package it chose has started, or why it has not."""
    change = await session.get(PackageChange, change_id, populate_existing=True)
    profile = await session.scalar(select(ResellerProfile).where(ResellerProfile.user_id == change.shop_id))
    if profile is None:
        return
    name = NoticeRow("📦", "پلن جدید", change.to_name, verbatim=True)
    if change.status == DONE:
        sub = await session.get(PgAdminSubscription, int(change.subscription_id))
        rows = [name, NoticeRow("💰", "از کیف پول", _money(change.amount)), *_end_rows(sub)]
        await notify_shop(session, profile, NoticeCard("✅ دورهٔ تازه شروع شد", rows))
        return
    rows = [name, NoticeRow("⚠️", "دلیل", str(change.error or ""))]
    await notify_shop(
        session, profile, NoticeCard("⛔ پلن جدید شروع نشد", rows, notes=[NEXT_PACKAGE_RETRY]), markup=renew_markup()
    )


async def notify_subscription_ending(session: AsyncSession, sub: PgAdminSubscription) -> None:
    """Warn that ``sub`` ends soon (the caller claims the warning first)."""
    profile = await _profile_of(session, sub)
    if profile is None:
        return
    if profile.shares_parent_package:
        await _notify_share_end(
            session, profile, sub, title="⏰ زمان نمایندگی شما رو به پایان است", note=SHARE_WARNING_NOTE,
            parent_title="⏰ زمان یک زیرمجموعه رو به پایان است",
        )
        return
    rows = _end_rows(sub)
    note = await _next_package_note(session, sub, profile) or WARNING_NOTE
    await notify_shop(session, profile, NoticeCard(WARNING_TITLE, rows, notes=[note]), markup=renew_markup())
    await notify_shop_owner(
        session, profile, NoticeCard("⏰ اشتراک یک نماینده رو به پایان است", [reseller_row(profile), *rows])
    )
    await _tell_children(session, profile, NoticeCard(
        "⏰ اشتراک نمایندهٔ بالادست شما رو به پایان است", rows,
        notes=[to_fa_digits(
            f"اگر تمدید نشود، فروش جدید شما از این تاریخ بسته می‌شود و {GRACE.days} روز بعد سرویس مشتریان شما قطع می‌شود."
        )],
    ))


async def notify_subscription_ended(session: AsyncSession, sub: PgAdminSubscription) -> None:
    """Say that ``sub`` ended and what closed with it."""
    profile = await _profile_of(session, sub)
    if profile is None:
        return
    if profile.shares_parent_package:
        await _notify_share_end(
            session, profile, sub, title="⛔ زمان نمایندگی شما تمام شد", note=SHARE_ENDED_NOTE,
            parent_title="⛔ زمان یک زیرمجموعه تمام شد",
        )
        return
    rows = _end_rows(sub)
    await notify_shop(session, profile, NoticeCard(EXPIRED_TITLE, rows, notes=[EXPIRED_NOTE]), markup=renew_markup())
    await notify_shop_owner(
        session, profile, NoticeCard("⛔ اشتراک یک نماینده تمام شد", [reseller_row(profile), *rows])
    )
    await _tell_children(session, profile, NoticeCard(
        "⛔ اشتراک نمایندهٔ بالادست شما تمام شد", rows,
        notes=[to_fa_digits(
            f"فروش جدید شما تا تمدید آن بسته است. اگر تا {GRACE.days} روز تمدید نشود، سرویس مشتریان شما هم قطع می‌شود."
        )],
    ))
