"""Owner and reseller alerts for PAYG billing.

Low balance: a reseller is warned once per level as the wallet drains (see
``LOW_BALANCE_WARN_LEVELS``); the admin who owns the reseller gets the same
warning. Billing problems (a tick that cannot bill a reseller) are announced to
that admin once per episode.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage
from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import BotUser, OrgPrincipal, ResellerProfile
from app.py_compat import StrEnum
from app.services.formatting import format_toman
from app.services.org_principals import DEPTH_OWNER, get_principal_by_reseller_profile
from app.services.platform_identity import deliverable_telegram_id
from app.services.reseller_access import parse_telegram_ids
from app.services.staff_notice_card import NoticeCard, NoticeRow

# Opens the shop operator's billing screen (the reseller hub entry ``res_billing``).
BILLING_SCREEN_CALLBACK = "nv:res:ra:res_billing"

logger = logging.getLogger(__name__)

LOW_BALANCE_WARN_LEVELS: tuple[int, ...] = (100_000, 50_000)


class TickIssue(StrEnum):
    NO_ADMIN = "no_admin"
    ADMIN_MISSING = "admin_missing"
    PANEL_UNAVAILABLE = "panel_unavailable"
    NO_TRAFFIC_FIELD = "no_traffic_field"
    RATE_ZERO = "rate_zero"
    WALLET_SHORT = "wallet_short"
    USAGE_HELD = "usage_held"


PANEL_TICK_ISSUES: tuple[TickIssue, ...] = (
    TickIssue.NO_ADMIN,
    TickIssue.ADMIN_MISSING,
    TickIssue.PANEL_UNAVAILABLE,
    TickIssue.NO_TRAFFIC_FIELD,
)

_TICK_ISSUE_TEXT: dict[TickIssue, str] = {
    TickIssue.NO_ADMIN: "هیچ ادمین پاسارگاردی به این نماینده متصل نیست",
    TickIssue.ADMIN_MISSING: "ادمین پاسارگارد این نماینده در پنل پیدا نشد",
    TickIssue.PANEL_UNAVAILABLE: "دریافت مصرف از پاسارگارد ناموفق بود",
    TickIssue.NO_TRAFFIC_FIELD: "پاسخ پاسارگارد فیلد مصرف ترافیک ندارد",
    TickIssue.RATE_ZERO: (
        "نرخ هر گیگ این نماینده صفر است؛ یک پلن مصرفی با نرخ مثبت به او بدهید "
        "(مصرف تا آن زمان نگه داشته می‌شود و بعد از اصلاح حساب می‌شود)"
    ),
}


def warn_band(balance: int) -> int | None:
    """Return the deepest warning level the balance has fallen to, or None above all levels."""
    reached = [level for level in LOW_BALANCE_WARN_LEVELS if int(balance) <= level]
    return min(reached) if reached else None


async def claim_low_balance_warning(
    session: AsyncSession,
    profile: ResellerProfile,
    balance: int,
) -> int | None:
    """Atomically claim the next warning level; return it when a notice must be sent.

    The recorded level follows the balance back up after a top-up, so the next
    drop below a level warns again. Only a deeper level than the recorded one
    produces a notice, which keeps repeated ticks idempotent.
    """
    band = warn_band(balance)
    seen = profile.billing_low_warned_level
    if seen is not None and (band is None or band > seen):
        await _record_recovered_level(session, profile, expected=int(seen), level=band)
        return None
    if band is None or (seen is not None and band >= seen):
        return None

    result = await session.execute(
        update(ResellerProfile)
        .where(
            ResellerProfile.user_id == int(profile.user_id),
            or_(
                ResellerProfile.billing_low_warned_level.is_(None),
                ResellerProfile.billing_low_warned_level > band,
            ),
        )
        .values(
            billing_low_warned_level=band,
            billing_low_warned_at=datetime.now(timezone.utc),
        )
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if result.rowcount != 1:
        return None
    await session.refresh(profile)
    return band


async def _record_recovered_level(
    session: AsyncSession,
    profile: ResellerProfile,
    *,
    expected: int,
    level: int | None,
) -> None:
    await session.execute(
        update(ResellerProfile)
        .where(
            ResellerProfile.user_id == int(profile.user_id),
            ResellerProfile.billing_low_warned_level == expected,
        )
        .values(billing_low_warned_level=level)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(profile)


async def _owner_recipients(
    session: AsyncSession, profile: ResellerProfile
) -> tuple[int | None, list[int]]:
    """Return ``(parent_shop_user_id, chat_ids)`` for the admin who owns this reseller.

    A sub-representative reports to the representative that created it; every
    other reseller reports to the platform admins.
    """
    principal = await get_principal_by_reseller_profile(session, int(profile.id))
    parent = (
        await session.get(OrgPrincipal, int(principal.parent_id))
        if principal is not None and principal.parent_id
        else None
    )
    if parent is not None and int(parent.depth) != DEPTH_OWNER and parent.bot_user_id:
        parent_user = await session.get(BotUser, int(parent.bot_user_id))
        parent_profile = (
            await session.get(ResellerProfile, int(parent.reseller_profile_id))
            if parent.reseller_profile_id
            else None
        )
        chat_ids: set[int] = set()
        tid = deliverable_telegram_id(getattr(parent_user, "telegram_id", None))
        if tid is not None:
            chat_ids.add(tid)
        if parent_profile is not None:
            chat_ids |= parse_telegram_ids(parent_profile.bot_admin_ids)
        if chat_ids:
            return int(parent.bot_user_id), sorted(chat_ids)
    return None, [int(i) for i in get_settings().admin_ids]


async def _claim_issue(session: AsyncSession, profile: ResellerProfile, issue: TickIssue) -> bool:
    """Record ``issue`` on the shop once; True only for the call that recorded it."""
    result = await session.execute(
        update(ResellerProfile)
        .where(
            ResellerProfile.user_id == int(profile.user_id),
            or_(
                ResellerProfile.billing_tick_issue.is_(None),
                ResellerProfile.billing_tick_issue != issue.value,
            ),
        )
        .values(billing_tick_issue=issue.value)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    if result.rowcount != 1:
        return False
    await session.refresh(profile)
    return True


async def report_tick_issue(
    session: AsyncSession,
    profile: ResellerProfile,
    issue: TickIssue,
) -> bool:
    """Tell the owner admin about a billing problem once per episode; True when announced."""
    if not await _claim_issue(session, profile, issue):
        return False
    owner_shop_id, owner_chat_ids = await _owner_recipients(session, profile)
    await _send_card(
        session, owner_shop_id, owner_chat_ids, _tick_issue_card(profile, issue),
        markup=_reseller_card_markup(profile, owner_shop_id),
    )
    return True


async def clear_tick_issue(
    session: AsyncSession,
    profile: ResellerProfile,
    issues: tuple[TickIssue, ...],
) -> None:
    """Forget a resolved problem so the same one is announced again if it returns."""
    if profile.billing_tick_issue not in {issue.value for issue in issues}:
        return
    await session.execute(
        update(ResellerProfile)
        .where(
            ResellerProfile.user_id == int(profile.user_id),
            ResellerProfile.billing_tick_issue.in_([issue.value for issue in issues]),
        )
        .values(billing_tick_issue=None)
        .execution_options(synchronize_session=False)
    )
    await session.commit()
    await session.refresh(profile)


WALLET_SHORT_TITLE = "⚠️ موجودی کیف پول برای هزینهٔ مصرف کافی نیست"
WALLET_SHORT_RESELLER_NOTE = "فروش و تحویل سرویس تازه تا شارژ کیف پول انجام نمی‌شود."
RESELLER_ICON = "🤝"
RESELLER_LABEL = "نماینده"


def _billing_markup() -> InlineKeyboardMarkup:
    """The reseller's own way to their billing screen and top-up."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="💳 صورتحساب و شارژ", callback_data=BILLING_SCREEN_CALLBACK),
    ]])


def reseller_row(profile: ResellerProfile) -> NoticeRow:
    name = profile.pg_admin_username or profile.web_username or f"#{profile.user_id}"
    return NoticeRow(RESELLER_ICON, RESELLER_LABEL, str(name), code=True, ltr=True)


async def announce_wallet_short(session: AsyncSession, profile: ResellerProfile) -> bool:
    """Tell the reseller and their owner once per episode that sales stopped for lack of funds."""
    if not await _claim_issue(session, profile, TickIssue.WALLET_SHORT):
        return False
    reseller = await session.get(BotUser, int(profile.user_id))
    reseller_tid = deliverable_telegram_id(getattr(reseller, "telegram_id", None))
    if reseller_tid is not None:
        await _send_card(
            session, int(profile.user_id), [reseller_tid],
            NoticeCard(WALLET_SHORT_TITLE, [], notes=[WALLET_SHORT_RESELLER_NOTE]), markup=_billing_markup(),
        )
    owner_shop_id, owner_chat_ids = await _owner_recipients(session, profile)
    owner_card = NoticeCard(
        "⚠️ موجودی نمایندهٔ مصرفی کافی نیست",
        [reseller_row(profile)],
        notes=["فروش و تحویل سرویس تازهٔ این نماینده تا شارژ کیف پول متوقف است."],
    )
    await _send_card(session, owner_shop_id, owner_chat_ids, owner_card, markup=_reseller_card_markup(profile, owner_shop_id))
    return True


@dataclass(frozen=True, slots=True)
class HeldUsage:
    """Usage of a credit shop that is not billed, in toman."""

    owed: int
    line: int
    available: int


def _usage_held_card(profile: ResellerProfile, held: HeldUsage) -> NoticeCard:
    notes = [
        "کیف پول این نماینده خالی است و مصرف او از خط اعتبار کم نمی‌شود.",
        "با روشن کردن «ثبت مصرف از خط اعتبار» در تنظیمات «پلن مصرفی»، این مبلغ هم از اعتبار کم می‌شود.",
    ]
    if held.owed >= held.available:
        notes.append("این مبلغ از اعتبار باقی‌مانده کمتر نیست؛ با روشن کردن آن، سرویس‌های این نماینده قطع می‌شوند.")
    return NoticeCard(
        "⚠️ مصرف نمایندهٔ مصرفی حساب نمی‌شود",
        [
            reseller_row(profile),
            NoticeRow("🧾", "مصرف ثبت‌نشده", format_toman(held.owed)),
            NoticeRow("💳", "خط اعتبار", format_toman(held.line)),
        ],
        notes=notes,
    )


async def announce_usage_held(session: AsyncSession, profile: ResellerProfile, held: HeldUsage) -> bool:
    """Tell the owner once per episode; a shop already announced as short of funds keeps that notice."""
    if profile.billing_tick_issue == TickIssue.WALLET_SHORT.value:
        return False
    if not await _claim_issue(session, profile, TickIssue.USAGE_HELD):
        return False
    owner_shop_id, owner_chat_ids = await _owner_recipients(session, profile)
    await _send_card(
        session, owner_shop_id, owner_chat_ids, _usage_held_card(profile, held),
        markup=_reseller_card_markup(profile, owner_shop_id),
    )
    return True


def _tick_issue_card(profile: ResellerProfile, issue: TickIssue) -> NoticeCard:
    return NoticeCard(
        "⚠️ مصرف نمایندهٔ مصرفی حساب نمی‌شود", [reseller_row(profile)], notes=[f"{_TICK_ISSUE_TEXT[issue]}."]
    )


@dataclass(frozen=True, slots=True)
class LowBalance:
    """What a low balance warning says: the amount level reached and the time left, whichever is known."""

    balance: int
    level: int | None = None
    time_left: str | None = None


def _balance_rows(low: LowBalance) -> list[NoticeRow]:
    rows = [NoticeRow("💰", "موجودی فعلی", format_toman(low.balance))]
    if low.time_left is not None:
        rows.append(NoticeRow("⏳", "با مصرف فعلی می‌ماند", low.time_left))
    if low.level is not None:
        rows.append(NoticeRow("📉", "حد هشدار", f"کمتر از {format_toman(low.level)}"))
    return rows


def _reseller_card(low: LowBalance) -> NoticeCard:
    return NoticeCard(
        "⚠️ موجودی کیف پول شما رو به اتمام است",
        _balance_rows(low),
        notes=["هزینهٔ مصرف از همین کیف پول کسر می‌شود. با تمام‌شدن موجودی، سرویس‌های شما قطع می‌شوند؛ لطفاً شارژ کنید."],
    )


def _owner_card(profile: ResellerProfile, low: LowBalance) -> NoticeCard:
    return NoticeCard(
        "⚠️ موجودی نمایندهٔ مصرفی کم است",
        [reseller_row(profile), *_balance_rows(low)],
        notes=["در صورت تمام‌شدن موجودی، سرویس‌های این نماینده قطع می‌شود."],
    )


async def notify_shop(
    session: AsyncSession, profile: ResellerProfile, card: NoticeCard, *, markup: InlineKeyboardMarkup | None = None
) -> None:
    """Send ``card`` to the person who runs this shop, when their Telegram is known."""
    person = await session.get(BotUser, int(profile.user_id))
    chat_id = deliverable_telegram_id(getattr(person, "telegram_id", None))
    if chat_id is not None:
        await _send_card(session, int(profile.user_id), [chat_id], card, markup=markup)


async def notify_shop_owner(session: AsyncSession, profile: ResellerProfile, card: NoticeCard) -> None:
    """Send ``card`` to whoever this shop reports to: its representative, or the platform admins."""
    owner_shop_id, owner_chat_ids = await _owner_recipients(session, profile)
    await _send_card(
        session, owner_shop_id, owner_chat_ids, card, markup=_reseller_card_markup(profile, owner_shop_id)
    )


async def notify_reseller(
    session: AsyncSession, profile: ResellerProfile, card: NoticeCard, *, markup: InlineKeyboardMarkup | None = None,
    from_platform: bool = False,
) -> bool:
    """Send ``card`` to the representative itself, with the way to its billing screen or with ``markup``.

    ``from_platform`` uses the platform's bot, for buttons only that bot answers. Returns whether it arrived.
    """
    reseller = await session.get(BotUser, int(profile.user_id))
    chat_id = deliverable_telegram_id(getattr(reseller, "telegram_id", None))
    if chat_id is None:
        return False
    shop_id = None if from_platform else int(profile.user_id)
    return await _send_card(session, shop_id, [chat_id], card, markup=markup or _billing_markup()) > 0


async def notify_low_balance(session: AsyncSession, profile: ResellerProfile, low: LowBalance) -> None:
    """Send the warning to the reseller and to the admin who owns the reseller."""
    reseller = await session.get(BotUser, int(profile.user_id))
    reseller_tid = deliverable_telegram_id(getattr(reseller, "telegram_id", None))
    owner_shop_id, owner_chat_ids = await _owner_recipients(session, profile)
    if reseller_tid is not None:
        await _send_card(
            session, int(profile.user_id), [reseller_tid], _reseller_card(low), markup=_billing_markup()
        )
    await _send_card(
        session, owner_shop_id, owner_chat_ids, _owner_card(profile, low),
        markup=_reseller_card_markup(profile, owner_shop_id),
    )


def _reseller_card_markup(profile: ResellerProfile, owner_shop_id: int | None) -> InlineKeyboardMarkup | None:
    """The platform owner opens the reseller card; a parent shop has no such screen."""
    if owner_shop_id is not None:
        return None
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🤝 کارت نماینده", callback_data=f"adm:resellers:view:{int(profile.user_id)}"),
    ]])


async def _send_card(
    session: AsyncSession,
    shop_user_id: int | None,
    chat_ids: list[int],
    card: NoticeCard,
    *,
    markup: InlineKeyboardMarkup | None = None,
) -> int:
    return await _send(session, shop_user_id, chat_ids, card.text(), markup=markup, rich=card.rich())


async def _send(
    session: AsyncSession,
    shop_user_id: int | None,
    chat_ids: list[int],
    text: str,
    *,
    markup: InlineKeyboardMarkup | None = None,
    rich: InputRichMessage | None = None,
) -> int:
    """Send through the shop's bot (the platform bot for the platform); ``rich`` first, ``text`` where refused."""
    if not chat_ids:
        return 0
    from app.bot import create_bot
    from app.services.notifications import _send_to_chats
    from app.services.reseller_bots import open_notify_bot_for_reseller

    bot, owned = (None, False)
    if shop_user_id is not None:
        bot, owned = await open_notify_bot_for_reseller(session, int(shop_user_id))
    if bot is None:
        bot, owned = create_bot(), True
    try:
        return await _send_to_chats(bot, chat_ids, text, markup=markup, rich=rich)
    finally:
        if owned:
            await bot.session.close()


async def notify_credit_use(session: AsyncSession, profile: ResellerProfile, *, level: int, used: int, limit: int) -> None:
    """Tell the reseller and their owner how much of the credit line is used (sent once per level)."""
    headline = "اعتبار شما تمام شد" if level >= 100 else f"{level}٪ از اعتبار شما استفاده شده"
    usage = [NoticeRow("📊", "استفاده‌شده", format_toman(used)), NoticeRow("💳", "سقف اعتبار", format_toman(limit))]
    reseller = await session.get(BotUser, int(profile.user_id))
    reseller_tid = deliverable_telegram_id(getattr(reseller, "telegram_id", None))
    if reseller_tid is not None:
        await _send_card(
            session, int(profile.user_id), [reseller_tid], NoticeCard(f"⚠️ {headline}", usage), markup=_billing_markup()
        )
    owner_shop_id, owner_chat_ids = await _owner_recipients(session, profile)
    await _send_card(
        session, owner_shop_id, owner_chat_ids,
        NoticeCard(f"⚠️ اعتبار نماینده: {level}٪", [reseller_row(profile), *usage]),
        markup=_reseller_card_markup(profile, owner_shop_id),
    )


# The title of each statement step and, when it needs one, what it means for the reseller.
STATEMENT_NOTICES: dict[int, tuple[str, str]] = {
    1: ("🧾 صورت‌حساب اعتبار صادر شد", ""),
    2: ("⏰ سررسید صورت‌حساب گذشت", "تا پرداخت، اعتبار تازه‌ای داده نمی‌شود."),
    3: ("⛔️ ساخت کاربر تازه بسته شد", "به دلیل بدهی سررسیدگذشته."),
    4: ("⛔️ تمدید و تغییر کاربران بسته شد", "به دلیل بدهی سررسیدگذشته."),
    5: ("🚫 حساب مسدود شد", "به دلیل بدهی سررسیدگذشته؛ با پرداخت خودکار باز می‌شود."),
}


async def notify_statement(
    session: AsyncSession, profile: ResellerProfile, *, notice: int, amount_due: int, due_text: str
) -> None:
    """Tell the reseller and their owner about a statement step (the caller claims it first)."""
    step = STATEMENT_NOTICES.get(int(notice))
    if step is None:
        return
    title, meaning = step
    due = [NoticeRow("💰", "مبلغ", format_toman(int(amount_due))), NoticeRow("📅", "سررسید", due_text, verbatim=True, ltr=True)]
    reseller = await session.get(BotUser, int(profile.user_id))
    reseller_tid = deliverable_telegram_id(getattr(reseller, "telegram_id", None))
    if reseller_tid is not None:
        await _send_card(
            session, int(profile.user_id), [reseller_tid], NoticeCard(title, due, notes=[meaning]),
            markup=_billing_markup(),
        )
    owner_shop_id, owner_chat_ids = await _owner_recipients(session, profile)
    await _send_card(
        session, owner_shop_id, owner_chat_ids, NoticeCard(title, [reseller_row(profile), *due], notes=[meaning]),
        markup=_reseller_card_markup(profile, owner_shop_id),
    )
