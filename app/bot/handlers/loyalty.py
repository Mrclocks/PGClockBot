"""Telegram Referral + Loyalty / Points UX (customer + staff manage)."""

from __future__ import annotations

import html
import logging
from dataclasses import dataclass

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage, Message, WebAppInfo
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.reseller_hub_groups import back_callback_for
from app.bot.tg_utils import safe_edit_text
from app.services.db_safe import rollback_quiet
from app.config import get_settings
from app.db.models import BotUser, LoyaltyReward, LoyaltyTier, PointsRule, Role
from app.services.club_rich import club_home_rich, discounts_rich, history_rich, referral_stats_rich, rewards_rich
from app.services.formatting import format_message, format_toman, format_uptime, kv_line
from app.services.report_rich_screens import (
    LOYALTY_OVERVIEW_TITLE,
    LOYALTY_STATE_OFF,
    LOYALTY_STATE_ON,
    loyalty_overview_rich,
)
from app.services.numbers import to_fa_digits
from app.services.loyalty import (
    EVENT_LABELS,
    REWARD_TYPE_LABELS,
    SETTING_LOYALTY_ENABLED,
    SETTING_POINTS_TO_WALLET_RATE,
    ensure_loyalty_defaults,
    get_tier_for_points,
    list_active_rewards,
    list_available_discounts,
    list_points_history,
    loyalty_enabled,
    next_redemption_key,
    points_balance,
    month_earned_points,
    overview_metrics,
    redeem_reward,
    referral_link,
    referral_stats,
)
from app.services.lucky_wheel import (
    PRIZE_TYPE_LABELS as WHEEL_PRIZE_TYPE_LABELS,
    get_user_wheel_status,
    list_active_pool,
    spin as wheel_spin,
    wheel_feature_enabled,
)
from app.services.customer_notice_buttons import GIFTS
from app.services.message_variables import DOMAIN_REFERRAL
from app.services.prize_gifts import (
    PrizeOutcome,
    needs_target_service,
    prize_value_text,
    stored_gift_result,
    typed_prize_value,
)
from app.services.service_scope import list_customer_services
from app.services.message_buttons import sender_miniapp_url
from app.services.users import current_shop_reseller_id, get_all_settings, get_setting, on, set_setting
from app.services.redact import user_safe_error
from app.services.rich_screens import CLUB, shows_rich
from app.services import bot_feedback_texts as feedback
from app.services.button_color_editor import PLATFORM_SCOPE
from app.services.screen_titles import screen_caption, screen_heading, screen_title, screen_title_html, with_caption
from app.services.date_display import format_date

# The club home every club screen backs up to.
CLUB_HOME = "nv:loy:home"
GIFTS_BUTTON = InlineKeyboardButton(text=GIFTS[0], callback_data=GIFTS[1])
REDEEM_ALERTS: dict[str | None, str] = {
    None: "جایزه با موفقیت دریافت شد ✅",
    PrizeOutcome.APPLIED: "جایزه با موفقیت دریافت شد ✅",
    PrizeOutcome.REVIEW: "امتیاز کسر شد؛ اعمال جایزه در حال بررسی است",
    PrizeOutcome.KEPT: "امتیاز کسر شد؛ جایزه در «هدیه‌های من» ماند",
    PrizeOutcome.SAVED: "جایزه به «هدیه‌های من» اضافه شد ✅",
}
WHEEL_GIFT_TEXT = "🎁 جایزه به «هدیه‌های من» اضافه شد؛ از آنجا سرویسی را که می‌خواهید انتخاب کنید."
logger = logging.getLogger(__name__)

router = Router(name="loyalty")


async def _points(session: AsyncSession, user: BotUser) -> int:
    """The customer's points in the shop of the bot in use."""
    return await points_balance(session, user, current_shop_reseller_id())

class LoyaltyManageStates(StatesGroup):
    edit_wallet_rate = State()
    edit_referral_text = State()

# ---------------------------------------------------------------------------
# Customer inline keyboards — secondary actions ONLY
# Main club subsets live on the reply keyboard (like wallet/support).
# Never mirror دعوت / امتیاز / جوایز / تاریخچه / خانه here.
# ---------------------------------------------------------------------------

def _ref_actions_keyboard(*, share_url: str | None = None, ui: dict | None = None) -> InlineKeyboardMarkup:
    """Invite extras: share URL + stats drill-down."""
    rows: list[list[InlineKeyboardButton]] = []
    if share_url:
        rows.append(
            [InlineKeyboardButton(text="📤 اشتراک‌گذاری لینک", url=share_url)]
        )
    rows.append([
        InlineKeyboardButton(text="📊 آمار دعوت", callback_data="ref:stats"),
        GIFTS_BUTTON,
    ])
    rows.append([kb.back_button(ui, CLUB_HOME)])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _points_extras_keyboard() -> InlineKeyboardMarkup:
    """Under امتیاز من — discounts are not a reply-KB main subset."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🏷 تخفیف‌های من", callback_data="loy:discounts")],
        ]
    )

def _rewards_redeem_keyboard(
    rewards: list, *, include_back: bool = False, ui: dict | None = None
) -> InlineKeyboardMarkup | None:
    """Per-reward redeem buttons (item pickers). Optional back only for callback trees."""
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=f"دریافت «{r.name}»",
                callback_data=f"loy:redeem:{r.id}",
            )
        ]
        for r in rewards
    ]
    if include_back:
        rows.append(
            [kb.back_button(ui, "loy:home")]
        )
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _hist_page_keyboard(
    *, page: int, has_more: bool, include_back: bool = False, ui: dict | None = None
) -> InlineKeyboardMarkup | None:
    nav_btns: list[InlineKeyboardButton] = []
    if page > 0:
        nav_btns.append(
            InlineKeyboardButton(text="◀️ قبلی", callback_data=f"loy:hist:{page - 1}")
        )
    if has_more:
        nav_btns.append(
            InlineKeyboardButton(text="بعدی ▶️", callback_data=f"loy:hist:{page + 1}")
        )
    rows: list[list[InlineKeyboardButton]] = []
    if nav_btns:
        rows.append(nav_btns)
    if include_back:
        rows.append(
            [kb.back_button(ui, "loy:home")]
        )
    if not rows:
        return None
    return InlineKeyboardMarkup(inline_keyboard=rows)

async def _bot_username(callback_or_message) -> str:
    bot = callback_or_message.bot
    me = await bot.get_me()
    return me.username or get_settings().bot_username or "bot"

async def build_referral_text(
    session: AsyncSession, db_user: BotUser, uname: str
) -> tuple[str, str, dict]:
    from app.services.rich_text import (
        outbound_setting_text,
        rich_plain_text,
        unpack_rich_text,
    )

    ui = await get_all_settings(session)
    link = referral_link(uname, db_user.referral_code)
    try:
        await ensure_loyalty_defaults(session, reseller_id=current_shop_reseller_id())
    except Exception:
        logger.debug("build_referral_text: ignored failure", exc_info=True)
    stats = await referral_stats(session, db_user.id, shop_id=current_shop_reseller_id())
    _, packed_ents = unpack_rich_text(ui.get("referral_text"))
    if packed_ents:
        extra = "\n".join(
            [
                "",
                f"👥 دعوت‌های موفق: {stats['qualified'] or stats['total']}",
                f"⭐ امتیاز از دعوت: {stats['earned_points']}",
                "",
                f"لینک دعوت:\n{link}",
            ]
        )
    else:
        extra = "\n".join(
            [
                "",
                kv_line("👥", "دعوت‌های موفق", str(stats["qualified"] or stats["total"])),
                kv_line("⭐", "امتیاز از دعوت", str(stats["earned_points"])),
                "",
                f"لینک دعوت:\n<code>{link}</code>",
            ]
        )
    try:
        text, send_kw = outbound_setting_text(
            ui.get("referral_text") or "",
            title="👥 دعوت دوستان",
            domain=DOMAIN_REFERRAL,
            append=extra,
            code=db_user.referral_code,
            link=link,
            shop_title=rich_plain_text(ui.get("shop_title")) or "",
        )
    except Exception:
        body = f"کد دعوت: <code>{db_user.referral_code}</code>\n{link}"
        text = format_message("👥 دعوت دوستان", body + extra)
        send_kw = {}
    return text, link, send_kw

@dataclass(frozen=True, slots=True)
class ClubSummary:
    """What the club overview shows, loaded once for both its text and its rich layout."""

    points: int
    tier: str
    to_next: int | None
    invites: int
    month_points: int


async def club_summary(session: AsyncSession, db_user: BotUser) -> ClubSummary:
    await session.refresh(db_user)
    shop_id = current_shop_reseller_id()
    try:
        await ensure_loyalty_defaults(session, reseller_id=shop_id)
    except Exception:
        logger.debug("club_summary: ignored failure", exc_info=True)
    points = await _points(session, db_user)
    tier = await get_tier_for_points(session, points)
    stats = await referral_stats(session, db_user.id, shop_id=shop_id)
    month = await month_earned_points(session, db_user.id, shop_id=shop_id)
    return ClubSummary(
        points=points, tier=tier.name or "", to_next=tier.points_to_next,
        invites=int(stats["qualified"] or stats["total"]), month_points=int(month),
    )


async def build_loyalty_text(session: AsyncSession, db_user: BotUser, summary: ClubSummary | None = None) -> str:
    summary = summary or await club_summary(session, db_user)
    ui = await get_all_settings(session)
    lines = [
        kv_line("⭐", "امتیاز شما", f"<b>{to_fa_digits(summary.points)}</b>"),
        kv_line("🏅", "سطح", html.escape(summary.tier)),
    ]
    if summary.to_next is not None:
        lines.append(kv_line("📈", "تا سطح بعد", f"{to_fa_digits(summary.to_next)} امتیاز"))
    lines.extend(
        [
            kv_line("👥", "دعوت‌های موفق", to_fa_digits(summary.invites)),
            kv_line("📅", "امتیاز این ماه", to_fa_digits(summary.month_points)),
        ]
    )
    return format_message(screen_title_html(ui, "c.loyalty"), with_caption("\n".join(lines), screen_caption(ui, "c.loyalty")))


async def club_home_screen(
    session: AsyncSession, db_user: BotUser, ui: dict
) -> tuple[str, InputRichMessage | None]:
    """The club overview as text, plus its rich layout when the desk's «باشگاه مشتریان» switch is on."""
    if not shows_rich(ui, CLUB):
        return await build_loyalty_text(session, db_user), None
    summary = await club_summary(session, db_user)
    text = await build_loyalty_text(session, db_user, summary)
    rich = club_home_rich(
        screen_title(ui, "c.loyalty"), points=summary.points, tier=summary.tier, to_next=summary.to_next,
        invites=summary.invites, month_points=summary.month_points,
    )
    return text, rich


def rewards_lines(rewards: list, points: int) -> list[str]:
    """The rewards screen: the points held, then each reward. Names and descriptions are staff-typed, so escaped."""
    lines = [kv_line("⭐", "امتیاز فعلی", f"<b>{to_fa_digits(points)}</b>"), ""]
    if not rewards:
        lines.append("هنوز جایزه‌ای تعریف نشده است.")
        return lines
    for r in rewards:
        type_label = REWARD_TYPE_LABELS.get(r.reward_type, r.reward_type)
        desc = (r.description or "").strip()
        lines.append(
            f"• <b>{html.escape(r.name or '')}</b>\n"
            f"  {html.escape(typed_prize_value(type_label, r.reward_type, r.reward_value))}"
            f" · هزینه: {to_fa_digits(r.points_cost)} امتیاز"
            + (f"\n  <i>{html.escape(desc)}</i>" if desc else "")
        )
    return lines


def history_body(rows: list, points: int) -> str:
    """The points history: one line per change, then the balance. A description can hold staff text: escaped."""
    if not rows:
        body = "تاریخچه‌ای نیست."
    else:
        body = "\n".join(
            f"{to_fa_digits(('+' if t.amount >= 0 else '') + str(t.amount))} — {html.escape(t.description or t.tx_type or '')}"
            for t in rows
        )
    return body + f"\n\nموجودی فعلی: <b>{to_fa_digits(points)}</b>"


# ---------------------------------------------------------------------------
# Staff ACL — fail closed; never use Owner PG from reseller path
# ---------------------------------------------------------------------------

async def resolve_loyalty_manage_scope(
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> tuple[int | None, bool] | None:
    """Return ``(scope_reseller_id, can_manage_tiers)`` or ``None`` if denied.

    - Platform admin on main bot → ``(None, True)``
    - Reseller actor on shop bot with loyalty perm → ``(owner_id, False)``
    - Anything else (incl. admin on reseller bot) → denied
    """
    if is_reseller_bot:
        from app.services.reseller_access import load_reseller_actor
        from app.services.resellers import has_bot_perm

        owner_id, profile = await load_reseller_actor(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        if not owner_id or not profile:
            return None
        if not has_bot_perm(profile, "loyalty"):
            return None
        return int(owner_id), False

    if db_user.role == Role.ADMIN.value:
        return None, True
    return None

def _rule_in_scope(rule: PointsRule, scope: int | None) -> bool:
    if scope is None:
        return rule.reseller_id is None
    return rule.reseller_id is not None and int(rule.reseller_id) == int(scope)

def _reward_in_scope(reward: LoyaltyReward, scope: int | None) -> bool:
    if scope is None:
        return reward.reseller_id is None
    return reward.reseller_id is not None and int(reward.reseller_id) == int(scope)

# ---------------------------------------------------------------------------
# Customer reply-keyboard openers
# ---------------------------------------------------------------------------

async def open_loyalty_home_message(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    push: bool = True,
) -> None:
    """Club hub: overview as a single inline hub panel."""
    from app.bot import menu_nav as nav
    from app.bot.nav_inline import loyalty_hub_keyboard, present_inline_only

    ui = await get_all_settings(session)
    if not await loyalty_enabled(session, reseller_id=current_shop_reseller_id()):
        disabled = format_message(screen_title_html(ui, "c.loyalty"), "این بخش فعلاً غیرفعال است.")
        if state is not None:
            await nav.set_nav_level(state, nav.NAV_LOYALTY, push=push)
        await present_inline_only(
            message, text=disabled, inline=loyalty_hub_keyboard(ui)
        )
        return
    text, rich = await club_home_screen(session, db_user, ui)
    if state is not None:
        await nav.set_nav_level(state, nav.NAV_LOYALTY, push=push)
    await present_inline_only(
        message,
        text=text + "\n\nیک بخش را از دکمه‌های زیر انتخاب کنید.",
        inline=loyalty_hub_keyboard(ui),
        rich_message=rich,
    )
    return

async def open_loyalty_referral_message(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    push: bool = True,
) -> None:
    """Invite subset: reply club KB + inline share/stats only."""
    from app.bot import menu_nav as nav

    uname = await _bot_username(message)
    text, link, send_kw = await build_referral_text(session, db_user, uname)
    share = f"https://t.me/share/url?url={link}&text="
    from app.bot.nav_inline import present_inline_only
    await nav.set_loy_step(state, "referral")
    ref_kb = _ref_actions_keyboard(share_url=share, ui=await get_all_settings(session))
    if state is not None:
        await nav.set_nav_level(state, nav.NAV_LOYALTY, push=push)
    # One message: referral text + share/stats inline (no chrome carrier).
    await present_inline_only(message, text=text, inline=ref_kb, **send_kw)
    return

async def open_loyalty_points_message(
    message: Message, session: AsyncSession, db_user: BotUser
) -> None:
    """Points overview; discounts inline. Inline nav: single message, no chrome."""
    ui = await get_all_settings(session)
    from app.bot.nav_inline import present_inline_only

    if not await loyalty_enabled(session, reseller_id=current_shop_reseller_id()):
        disabled = format_message(screen_title_html(ui, "c.loyalty"), "این بخش فعلاً غیرفعال است.")
        await present_inline_only(
            message,
            text=disabled,
            inline=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        kb.back_button(ui, "nv:loy:home")
                    ]
                ]
            ),
        )
        return
    text, rich = await club_home_screen(session, db_user, ui)
    extras = _points_extras_keyboard()
    rows = list(extras.inline_keyboard)
    rows.append(
        [kb.back_button(ui, "nv:loy:home")]
    )
    await present_inline_only(
        message,
        text=text,
        inline=InlineKeyboardMarkup(inline_keyboard=rows),
        rich_message=rich,
    )
    return

async def open_loyalty_rewards_message(
    message: Message, session: AsyncSession, db_user: BotUser
) -> None:
    """Rewards list; redeem pickers inline (not main nav)."""
    ui = await get_all_settings(session)
    from app.bot.nav_inline import present_inline_only

    await session.refresh(db_user)
    rewards = await list_active_rewards(session, reseller_id=current_shop_reseller_id())
    points = await _points(session, db_user)
    body = format_message("🎁 جوایز", "\n".join(rewards_lines(rewards, points)))
    rich = rewards_rich(rewards, points, REWARD_TYPE_LABELS) if shows_rich(ui, CLUB) else None
    redeem_kb = _rewards_redeem_keyboard(rewards, include_back=True, ui=ui)
    if redeem_kb is None:
        redeem_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    kb.back_button(ui, "nv:loy:home")
                ]
            ]
        )
    else:
        rows = list(redeem_kb.inline_keyboard)
        # replace loy:home back with nv:loy:home for hub re-open
        rows = [
            [
                InlineKeyboardButton(text=b.text, callback_data="nv:loy:home")
                if b.callback_data == "loy:home"
                else b
                for b in row
            ]
            for row in rows
        ]
        redeem_kb = InlineKeyboardMarkup(inline_keyboard=rows)
    await present_inline_only(message, text=body, inline=redeem_kb, rich_message=rich)
    return

# The Mini App's wheel screen (#wheel); opened from the bot's wheel menu.
WHEEL_MINIAPP_VIEW = "wheel"
WHEEL_MINIAPP_LABEL = "🎡 گردونه در مینی‌اپ"


def _wheel_spin_keyboard(*, can_spin: bool, ui: dict | None = None, miniapp_url: str = "") -> InlineKeyboardMarkup:
    """Spin, the Mini App's wheel screen (only while this bot's Mini App is open), refresh and back."""
    rows: list[list[InlineKeyboardButton]] = []
    if can_spin:
        rows.append(
            [InlineKeyboardButton(text="🎡 بچرخ", callback_data="loy:wheel:spin")]
        )
    if miniapp_url:
        # No custom emoji on a web_app button: some clients then open it without initData.
        rows.append([InlineKeyboardButton(text=WHEEL_MINIAPP_LABEL, web_app=WebAppInfo(url=miniapp_url))])
    rows.append(
        [InlineKeyboardButton(text="🔄 به‌روزرسانی", callback_data="loy:wheel:hub")]
    )
    rows.append([kb.back_button(ui, CLUB_HOME)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def wheel_miniapp_url(session: AsyncSession) -> str:
    """This bot's Mini App wheel screen while its Mini App is open to customers, else ""."""
    base = await sender_miniapp_url(session, current_shop_reseller_id())
    return f"{base}#{WHEEL_MINIAPP_VIEW}" if base else ""


async def _wheel_keyboard(session: AsyncSession, *, can_spin: bool) -> InlineKeyboardMarkup:
    return _wheel_spin_keyboard(
        can_spin=can_spin, ui=await get_all_settings(session), miniapp_url=await wheel_miniapp_url(session)
    )

async def _build_wheel_hub_text(session: AsyncSession, db_user: BotUser) -> tuple[str, bool]:
    status = await get_user_wheel_status(session, db_user)
    if not status.enabled:
        return "چرخ شانس فعلاً غیرفعال است.", False
    pool = await list_active_pool(session, reseller_id=current_shop_reseller_id())
    lines = [
        kv_line("⭐", "امتیاز شما", to_fa_digits(status.points_balance)),
        kv_line("🎟", "هزینه هر چرخش", f"{status.spin_cost} امتیاز" if status.spin_cost else "رایگان"),
        kv_line("🎁", "چرخش رایگان باقی‌مانده", str(status.free_spins_left)),
    ]
    if status.daily_limit > 0:
        lines.append(
            kv_line(
                "📅",
                "چرخش امروز",
                f"{status.spins_today} / {status.daily_limit}",
            )
        )
    if status.cooldown_remaining > 0:
        lines.append(kv_line("⏳", "زمان انتظار", format_uptime(status.cooldown_remaining)))
    if status.block_reason:
        lines.extend(["", f"⚠️ {html.escape(status.block_reason)}"])
    if pool:
        lines.extend(["", "<b>بخش‌های فعال:</b>"])
        for p in pool[:12]:
            type_label = WHEEL_PRIZE_TYPE_LABELS.get(p.prize_type, p.prize_type)
            lines.append(
                f"• {html.escape(p.label or '')} "
                f"<i>({html.escape(typed_prize_value(type_label, p.prize_type, p.prize_value))})</i>"
            )
    else:
        lines.extend(["", "هنوز جایزه‌ای برای چرخ تعریف نشده است."])
    return "\n".join(lines), status.can_spin

async def open_loyalty_wheel_message(
    message: Message, session: AsyncSession, db_user: BotUser
) -> None:
    """Lucky wheel hub: status + inline spin."""
    ui = await get_all_settings(session)
    from app.bot.nav_inline import present_inline_only

    if not await loyalty_enabled(session, reseller_id=current_shop_reseller_id()):
        disabled = format_message(screen_title_html(ui, "c.loyalty"), "این بخش فعلاً غیرفعال است.")
        await present_inline_only(
            message,
            text=disabled,
            inline=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        kb.back_button(ui, "nv:loy:home")
                    ]
                ]
            ),
        )
        return
    body, can_spin = await _build_wheel_hub_text(session, db_user)
    await present_inline_only(
        message,
        text=format_message("🎡 چرخ شانس", body),
        inline=_wheel_spin_keyboard(can_spin=can_spin, ui=ui, miniapp_url=await wheel_miniapp_url(session)),
    )
    return

async def open_loyalty_history_message(
    message: Message, session: AsyncSession, db_user: BotUser
) -> None:
    """History; pagination inline only when needed."""
    ui = await get_all_settings(session)
    from app.bot.nav_inline import present_inline_only

    rows = await list_points_history(session, db_user.id, shop_id=current_shop_reseller_id(), limit=8, offset=0)
    await session.refresh(db_user)
    points = await _points(session, db_user)
    title_body = format_message("📜 تاریخچه امتیاز", history_body(rows, points))
    rich = history_rich(rows, points) if shows_rich(ui, CLUB) else None
    page_kb = _hist_page_keyboard(
        page=0, has_more=len(rows) >= 8, include_back=False
    )
    rows_kb: list[list[InlineKeyboardButton]] = []
    if page_kb is not None:
        rows_kb.extend(page_kb.inline_keyboard)
    rows_kb.append(
        [kb.back_button(ui, "nv:loy:home")]
    )
    await present_inline_only(
        message,
        text=title_body,
        inline=InlineKeyboardMarkup(inline_keyboard=rows_kb),
        rich_message=rich,
    )
    return

async def open_referral_message(message: Message, session: AsyncSession, db_user: BotUser) -> None:
    """Legacy reply entry — invite is a subset of customer club."""
    await open_loyalty_referral_message(message, session, db_user, state=None, push=True)

# ---------------------------------------------------------------------------
# Staff reply-keyboard openers
# ---------------------------------------------------------------------------

async def _staff_loyalty_answer(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    text: str,
    *,
    can_tiers: bool,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    content_inline: InlineKeyboardMarkup | None = None,
    content_caption: str | None = None,
    state: FSMContext | None = None,
    rich_message: InputRichMessage | None = None,
) -> None:
    """Staff loyalty leaf/hub — one inline panel (edit-in-place on callbacks)."""
    _ = content_caption
    from app.bot.nav_inline import (
        admin_loyalty_manage_hub_keyboard,
        present_inline_only,
        with_inline_back,
    )
    from app.services.users import get_all_settings

    ui = await get_all_settings(session)
    hub_back = back_callback_for("res_loyalty") if is_reseller_bot else "nv:adm:marketing"
    leaf_back = "nv:adm:loy"
    if content_inline is not None:
        inline = with_inline_back(content_inline, ui, leaf_back)
    else:
        inline = admin_loyalty_manage_hub_keyboard(
            ui, include_tiers=can_tiers, back_callback=hub_back
        )
    await present_inline_only(message, text=text, inline=inline, rich_message=rich_message)
    _ = db_user
    _ = state
    return

async def open_admin_loyalty_hub(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext | None = None,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
    push: bool = True,
) -> None:
    from app.bot import menu_nav as nav

    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await message.answer("دسترسی به مدیریت باشگاه مشتریان ندارید.")
        return
    scope, can_tiers = scope_info
    await ensure_loyalty_defaults(session, reseller_id=scope)
    enabled = await loyalty_enabled(session, reseller_id=scope)
    status = "فعال ✅" if enabled else "غیرفعال ⛔️"
    who = "فروشگاه شما" if scope is not None else "پلتفرم"
    extra = ""
    if not can_tiers:
        extra = "\nسطح‌ها سراسری‌اند و فقط ادمین پلتفرم مدیریت می‌کند."
    from app.bot.nav_inline import (
        admin_loyalty_manage_hub_keyboard,
        present_inline_only,
    )
    from app.services.users import get_all_settings

    ui = await get_all_settings(session)
    body = (
        with_caption(f"{screen_heading(ui, 'a.loyalty')} ({who})", f"وضعیت: <b>{status}</b>", screen_caption(ui, "a.loyalty"))
        + f"{extra}"
    )
    if state is not None:
        await nav.set_nav_level(state, nav.NAV_ADMIN_LOYALTY, push=push)
    await present_inline_only(
        message,
        text=body,
        inline=admin_loyalty_manage_hub_keyboard(
            ui,
            include_tiers=can_tiers,
            back_callback=(
                back_callback_for("res_loyalty") if is_reseller_bot else "nv:adm:marketing"
            ),
        ),
    )
    return

async def open_admin_loyalty_overview(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    scope, can_tiers = scope_info
    await ensure_loyalty_defaults(session, reseller_id=scope)
    metrics = await overview_metrics(session, reseller_id=scope)
    enabled = await loyalty_enabled(session, reseller_id=scope)
    lines = [
        kv_line("🔘", "وضعیت", LOYALTY_STATE_ON if enabled else LOYALTY_STATE_OFF),
        kv_line("👥", "دعوت‌ها", str(metrics.get("total_referrals") or 0)),
        kv_line("✅", "واجد شرایط", str(metrics.get("qualified_referrals") or 0)),
        kv_line("⭐", "امتیاز صادرشده", str(metrics.get("points_issued") or 0)),
        kv_line("♻️", "امتیاز بازخرید", str(metrics.get("points_redeemed") or 0)),
        kv_line("💰", "اعتبار کیف از جایزه", str(metrics.get("wallet_credits_issued") or 0)),
        kv_line("🎁", "جوایز فعال", str(metrics.get("active_rewards") or 0)),
    ]
    await _staff_loyalty_answer(
        message,
        session,
        db_user,
        format_message(LOYALTY_OVERVIEW_TITLE, "\n".join(lines)),
        can_tiers=can_tiers,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        rich_message=loyalty_overview_rich(metrics, enabled=enabled),
    )

async def _scoped_rules(session: AsyncSession, scope: int | None) -> list[PointsRule]:
    if scope is None:
        q = select(PointsRule).where(PointsRule.reseller_id.is_(None))
    else:
        q = select(PointsRule).where(PointsRule.reseller_id == int(scope))
    return list(
        (
            await session.execute(q.order_by(PointsRule.sort_order.asc(), PointsRule.id.asc()))
        ).scalars().all()
    )

async def _scoped_rewards(session: AsyncSession, scope: int | None) -> list[LoyaltyReward]:
    if scope is None:
        q = select(LoyaltyReward).where(LoyaltyReward.reseller_id.is_(None))
    else:
        q = select(LoyaltyReward).where(LoyaltyReward.reseller_id == int(scope))
    return list(
        (
            await session.execute(
                q.order_by(LoyaltyReward.sort_order.asc(), LoyaltyReward.id.asc())
            )
        ).scalars().all()
    )

def _staff_rules_markup(rules: list[PointsRule]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for r in rules[:20]:
        mark = "✅" if r.enabled else "⛔️"
        label = EVENT_LABELS.get(r.event_key, r.name)[:28]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{mark} {label}",
                    callback_data=f"loyadm:rule:tog:{r.id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="✏️ ویرایش قوانین", callback_data="lye:r")])
    rows.append(
        [InlineKeyboardButton(text="🔄 تازه‌سازی", callback_data="loyadm:rules")]
    )
    rows.append(
        [kb.back_button(None, "nv:adm:loy")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)

def _staff_rewards_markup(rewards: list[LoyaltyReward]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for r in rewards[:20]:
        if r.archived:
            continue
        mark = "✅" if r.enabled else "⛔️"
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{mark} {r.name[:28]}",
                    callback_data=f"loyadm:rew:tog:{r.id}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="✏️ ویرایش و افزودن جایزه", callback_data="lye:w")])
    rows.append(
        [InlineKeyboardButton(text="🔄 تازه‌سازی", callback_data="loyadm:rewards")]
    )
    rows.append(
        [kb.back_button(None, "nv:adm:loy")]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)

async def open_admin_loyalty_rules(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    scope, can_tiers = scope_info
    await ensure_loyalty_defaults(session, reseller_id=scope)
    rules = await _scoped_rules(session, scope)
    if not rules:
        body = "قانونی تعریف نشده — پیش‌فرض‌ها را از وب‌پنل هم می‌توانید ببینید."
    else:
        lines = []
        for r in rules:
            ev = EVENT_LABELS.get(r.event_key, r.event_key)
            mode = "به‌ازای گیگ" if r.amount_mode == "per_gb" else "ثابت"
            st = "فعال" if r.enabled else "خاموش"
            lines.append(f"• <b>{html.escape(r.name or '')}</b>\n  {ev} · {mode}: {to_fa_digits(r.amount)} · {st}")
        body = "\n".join(lines)
    await _staff_loyalty_answer(
        message,
        session,
        db_user,
        format_message(
            "📐 قوانین امتیاز",
            body + "\n\nبرای روشن/خاموش کردن از دکمه‌های زیر استفاده کنید.",
        ),
        can_tiers=can_tiers,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        content_inline=_staff_rules_markup(rules),
        content_caption="قوانین:",
    )

async def open_admin_loyalty_rewards(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    scope, can_tiers = scope_info
    await ensure_loyalty_defaults(session, reseller_id=scope)
    rewards = await _scoped_rewards(session, scope)
    active = [r for r in rewards if not r.archived]
    if not active:
        body = "جایزه‌ای نیست."
    else:
        lines = []
        for r in active:
            tl = REWARD_TYPE_LABELS.get(r.reward_type, r.reward_type)
            st = "فعال" if r.enabled else "خاموش"
            lines.append(
                f"• <b>{html.escape(r.name or '')}</b>\n  {html.escape(typed_prize_value(tl, r.reward_type, r.reward_value))}"
                f" · {to_fa_digits(r.points_cost)} امتیاز · {st}"
            )
        body = "\n".join(lines)
    await _staff_loyalty_answer(
        message,
        session,
        db_user,
        format_message(
            "🎁 جوایز باشگاه",
            body + "\n\nبا دکمه‌ها روشن/خاموش کنید؛ ویرایش و افزودن با «✏️ ویرایش و افزودن جایزه».",
        ),
        can_tiers=can_tiers,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        content_inline=_staff_rewards_markup(rewards),
        content_caption="جوایز:",
    )

async def open_admin_loyalty_tiers(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    scope, can_tiers = scope_info
    if not can_tiers:
        await _staff_loyalty_answer(
            message,
            session,
            db_user,
            "سطح‌ها سراسری‌اند و فقط ادمین پلتفرم می‌تواند آن‌ها را مدیریت کند.",
            can_tiers=False,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    await ensure_loyalty_defaults(session, reseller_id=scope)
    tiers = list(
        (
            await session.execute(
                select(LoyaltyTier).order_by(LoyaltyTier.sort_order.asc(), LoyaltyTier.id.asc())
            )
        ).scalars().all()
    )
    if not tiers:
        body = "سطحی تعریف نشده."
    else:
        lines = []
        for t in tiers:
            mx = "∞" if t.max_points is None else str(t.max_points)
            lines.append(
                f"• <b>{t.name}</b> — {t.min_points} تا {mx}"
                f" · ضریب {int(t.multiplier_bps or 10000) / 100:.0f}٪"
            )
        body = "\n".join(lines)
    await _staff_loyalty_answer(
        message,
        session,
        db_user,
        format_message(
            "🏅 سطوح باشگاه",
            body + "\n\nسطوح سراسری‌اند و فقط ادمین پلتفرم آن‌ها را ویرایش می‌کند.",
        ),
        can_tiers=True,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        content_inline=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="✏️ ویرایش سطوح", callback_data="lye:t")]]
        ),
        content_caption="سطوح:",
    )

def wheel_settings_callback(scope: int | None) -> str:
    """The settings editor group of the wheel: the shop's own (``res``) or the platform's (``adm``)."""
    return "res:st:sub:loyalty:wheel" if scope is not None else "adm:st:sub:loyalty:wheel"


def _staff_settings_markup(*, enabled: bool, scope: int | None) -> InlineKeyboardMarkup:
    mark = "✅ فعال" if enabled else "⛔️ غیرفعال"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"باشگاه: {mark}",
                    callback_data="loyadm:tog:enabled",
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ نرخ امتیاز→کیف پول",
                    callback_data="loyadm:edit:rate",
                )
            ],
            [InlineKeyboardButton(text="🎡 تنظیمات چرخ شانس", callback_data=wheel_settings_callback(scope))],
            [InlineKeyboardButton(text="🎁 جوایز چرخ شانس", callback_data="lye:p")],
            [InlineKeyboardButton(text="🔄 تازه‌سازی", callback_data="loyadm:settings")],
            [kb.back_button(None, "nv:adm:loy")],
        ]
    )

async def open_admin_loyalty_settings(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    scope, can_tiers = scope_info
    await ensure_loyalty_defaults(session, reseller_id=scope)
    enabled = await loyalty_enabled(session, reseller_id=scope)
    rate = await get_setting(
        session, SETTING_POINTS_TO_WALLET_RATE, "100", reseller_id=scope
    )
    body = "\n".join(
        [
            kv_line("🔘", "باشگاه", "فعال" if enabled else "غیرفعال"),
            kv_line("💱", "نرخ امتیاز→تومان", str(rate)),
            "",
            "تغییر وضعیت و نرخ از دکمه‌های اینلاین؛ جزئیات بیشتر در وب‌پنل.",
        ]
    )
    await _staff_loyalty_answer(
        message,
        session,
        db_user,
        format_message("⚙️ تنظیمات باشگاه", body),
        can_tiers=can_tiers,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        content_inline=_staff_settings_markup(enabled=enabled, scope=scope),
        content_caption="تنظیمات:",
    )

async def open_admin_loyalty_ref_text(
    message: Message,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> None:
    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    scope, can_tiers = scope_info
    # Reseller may edit referral text only with shop_settings (same as web panel)
    if scope is not None:
        from app.services.reseller_access import load_reseller_actor
        from app.services.resellers import has_bot_perm

        _, profile = await load_reseller_actor(
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        if not profile or not (
            has_bot_perm(profile, "loyalty") and has_bot_perm(profile, "shop_settings")
        ):
            await _staff_loyalty_answer(
                message,
                session,
                db_user,
                "ویرایش متن دعوت نیاز به دسترسی «تنظیمات فروشگاه» هم دارد.",
                can_tiers=False,
                is_reseller_bot=is_reseller_bot,
                reseller_owner_id=reseller_owner_id,
            )
            return
    from app.services.rich_text import rich_plain_text

    cur = await get_setting(session, "referral_text", "", reseller_id=scope)
    preview = (rich_plain_text(cur) or "").strip() or "—"
    if len(preview) > 400:
        preview = preview[:399] + "…"
    from app.bot.nav_input import ask_text

    await ask_text(
        message,
        state,
        prompt=format_message(
            "📝 متن دعوت",
            f"فعلی:\n<code>{preview}</code>\n\n"
            "متغیرها: <code>{code}</code> و <code>{link}</code>\n"
            "متن جدید را بفرستید یا «انصراف» بزنید.\n"
            "<i>ایموجی پریمیوم از همین‌جا حفظ می‌شود.</i>",
        ),
        cancel_code="loy_stf",
        fsm_state=LoyaltyManageStates.edit_referral_text,
        edit=False,
    )
    await state.update_data(
        _loy_edit_scope=scope if scope is not None else 0,
        _loy_edit_is_shop=1 if scope is not None else 0,
        _loy_edit_reseller_bot=1 if is_reseller_bot else 0,
        _loy_edit_owner=int(reseller_owner_id or 0),
    )
    _ = can_tiers

# ---------------------------------------------------------------------------
# Customer callbacks (legacy inline)
# ---------------------------------------------------------------------------

@router.callback_query(F.data == "ref:home")
async def referral_home(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    await callback.answer()
    uname = await _bot_username(callback)
    text, link, send_kw = await build_referral_text(session, db_user, uname)
    share = f"https://t.me/share/url?url={link}&text="
    if callback.message:
        await safe_edit_text(
            callback.message,
            text,
            reply_markup=_ref_actions_keyboard(share_url=share, ui=await get_all_settings(session)),
            **send_kw,
        )

@router.callback_query(F.data == "ref:stats")
async def referral_stats_cb(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    await callback.answer()
    stats = await referral_stats(session, db_user.id, shop_id=current_shop_reseller_id())
    body = "\n".join(
        [
            kv_line("👤", "کل دعوت‌شده‌ها", to_fa_digits(stats["total"])),
            kv_line("✅", "واجد شرایط", to_fa_digits(stats["qualified"])),
            kv_line("⭐", "امتیاز کسب‌شده", to_fa_digits(stats["earned_points"])),
        ]
    )
    ui = await get_all_settings(session)
    markup = InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, "ref:home")]])
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("📊 آمار دعوت", body),
            reply_markup=markup,
            rich_message=referral_stats_rich(stats) if shows_rich(ui, CLUB) else None,
        )

@router.callback_query(F.data == "loy:home")
async def loyalty_home(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    """Legacy/deep-link entry — content + discounts extra only (nav = reply KB)."""
    await callback.answer()
    if not await loyalty_enabled(session, reseller_id=current_shop_reseller_id()):
        ui = await get_all_settings(session)
        if callback.message:
            await safe_edit_text(
                callback.message,
                format_message(screen_title_html(ui, "c.loyalty"), "این بخش فعلاً غیرفعال است."),
                reply_markup=kb.back_home(ui),
            )
        return
    text, rich = await club_home_screen(session, db_user, await get_all_settings(session))
    if callback.message:
        extras = _points_extras_keyboard()
        await safe_edit_text(
            callback.message,
            text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[*extras.inline_keyboard, [kb.home_button(None)]]),
            rich_message=rich,
        )

@router.callback_query(F.data == "loy:rewards")
async def loyalty_rewards(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    await callback.answer()
    await session.refresh(db_user)
    rewards = await list_active_rewards(session, reseller_id=current_shop_reseller_id())
    points = await _points(session, db_user)
    ui = await get_all_settings(session)
    rich = rewards_rich(rewards, points, REWARD_TYPE_LABELS) if shows_rich(ui, CLUB) else None
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("🎁 جوایز", "\n".join(rewards_lines(rewards, points))),
            reply_markup=_rewards_redeem_keyboard(rewards, include_back=True, ui=ui),
            rich_message=rich,
        )

@router.callback_query(F.data.startswith("loy:redeem:"))
async def loyalty_redeem(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    try:
        reward_id = int(callback.data.split(":")[-1])
    except (TypeError, ValueError):
        await callback.answer(feedback.INVALID, show_alert=True)
        return

    reward = await session.get(LoyaltyReward, reward_id)
    if not reward or not reward.enabled or reward.archived:
        await callback.answer("جایزه فعال نیست", show_alert=True)
        return

    if needs_target_service(reward.reward_type):
        services = await list_customer_services(session, db_user.id, current_shop_reseller_id(), limit=10)
        if not services:
            await callback.answer("سرویس فعالی ندارید", show_alert=True)
            return
        if len(services) == 1:
            await _do_redeem(callback, session, db_user, reward_id, services[0].id)
            return
        rows = [
            [
                InlineKeyboardButton(
                    text=s.pg_username or f"سرویس #{s.id}",
                    callback_data=f"loy:redeemsvc:{reward_id}:{s.id}",
                )
            ]
            for s in services
        ]
        rows.append([InlineKeyboardButton(text="انصراف", callback_data="loy:rewards")])
        await callback.answer()
        if callback.message:
            await safe_edit_text(
                callback.message,
                format_message("🎁 انتخاب سرویس", "سرویسی که جایزه روی آن اعمال شود را انتخاب کنید:"),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
            )
        return

    await _do_redeem(callback, session, db_user, reward_id, None)

@router.callback_query(F.data.startswith("loy:redeemsvc:"))
async def loyalty_redeem_svc(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    parts = (callback.data or "").split(":")
    try:
        reward_id = int(parts[2])
        service_id = int(parts[3])
    except (IndexError, TypeError, ValueError):
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    await _do_redeem(callback, session, db_user, reward_id, service_id)

async def _do_redeem(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    reward_id: int,
    service_id: int | None,
) -> None:
    key = await next_redemption_key(session, int(db_user.id), reward_id, service_id)
    try:
        red = await redeem_reward(
            session,
            db_user,
            reward_id,
            service_id=service_id,
            idempotency_key=key,
        )
    except ValueError as e:
        await callback.answer(user_safe_error(e, limit=180), show_alert=True)
        return
    except Exception:
        await callback.answer("خطا در بازخرید. دوباره تلاش کنید.", show_alert=True)
        return
    gift = stored_gift_result(red.meta_json)
    await callback.answer(REDEEM_ALERTS.get(gift.outcome if gift else None, REDEEM_ALERTS[None]), show_alert=True)
    await session.refresh(db_user)
    type_label = REWARD_TYPE_LABELS.get(red.reward_type, red.reward_type)
    lines = [
        html.escape(gift.message) if gift else "جایزه اعمال شد.",
        kv_line("🎁", "نوع", type_label),
    ]
    shown_value = prize_value_text(red.reward_type, red.reward_value)
    if shown_value is not None:
        lines.append(kv_line("📦", "مقدار", shown_value))
    lines.append(kv_line("⭐", "امتیاز باقی‌مانده", str(await _points(session, db_user))))
    if red.reward_type == "discount_percent" and red.discount_code:
        lines.extend(
            [
                "",
                kv_line("🏷", "کد تخفیف", f"<code>{red.discount_code}</code>"),
                "در خرید بعدی از دکمه «کد تخفیف» استفاده کنید.",
            ]
        )
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("✅ بازخرید موفق", "\n".join(lines)),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    *([[GIFTS_BUTTON]] if gift and gift.outcome != PrizeOutcome.APPLIED else []),
                    [
                        kb.back_button(await get_all_settings(session), "loy:rewards")
                    ],
                ]
            ),
        )

@router.callback_query(F.data == "loy:wheel:hub")
async def loyalty_wheel_hub(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    await callback.answer()
    if not await wheel_feature_enabled(session, reseller_id=current_shop_reseller_id()):
        if callback.message:
            await safe_edit_text(
                callback.message,
                format_message("🎡 چرخ شانس", "چرخ شانس فعلاً غیرفعال است."),
                reply_markup=InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(await get_all_settings(session), CLUB_HOME)]]),
            )
        return
    body, can_spin = await _build_wheel_hub_text(session, db_user)
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("🎡 چرخ شانس", body),
            reply_markup=await _wheel_keyboard(session, can_spin=can_spin),
        )

@router.callback_query(F.data == "loy:wheel:spin")
async def loyalty_wheel_spin(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    """Server-side spin — stable slot key (not callback.id) prevents double-tap."""
    if not await wheel_feature_enabled(session, reseller_id=current_shop_reseller_id()):
        await callback.answer("چرخ شانس غیرفعال است", show_alert=True)
        return
    from sqlalchemy import func, select

    from app.db.models import LuckyWheelSpin

    spins_done = int(
        (
            await session.execute(
                select(func.count())
                .select_from(LuckyWheelSpin)
                .where(LuckyWheelSpin.user_id == int(db_user.id))
            )
        ).scalar_one()
        or 0
    )
    key = f"tg:wheel:{db_user.id}:{spins_done}"
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("🎡 چرخ شانس", "در حال چرخش…"),
            reply_markup=None,
        )
    try:
        result = await wheel_spin(session, db_user, idempotency_key=key)
    except ValueError as e:
        await callback.answer(user_safe_error(e, limit=180), show_alert=True)
        body, can_spin = await _build_wheel_hub_text(session, db_user)
        if callback.message:
            await safe_edit_text(
                callback.message,
                format_message("🎡 چرخ شانس", body),
                reply_markup=await _wheel_keyboard(session, can_spin=can_spin),
            )
        return
    except Exception:
        # The spin key makes a retry safe: an applied spin is found again, never repeated.
        logger.warning("wheel spin failed user=%s", db_user.id, exc_info=True)
        await rollback_quiet(session)
        await callback.answer("خطا در چرخش. دوباره تلاش کنید.", show_alert=True)
        body, can_spin = await _build_wheel_hub_text(session, db_user)
        if callback.message:
            await safe_edit_text(
                callback.message,
                format_message("🎡 چرخ شانس", body),
                reply_markup=await _wheel_keyboard(session, can_spin=can_spin),
            )
        return

    await callback.answer("نتیجه آماده است ✅")
    await session.refresh(db_user)
    type_label = WHEEL_PRIZE_TYPE_LABELS.get(result.prize_type, result.prize_type)
    lines = [
        "نتیجه چرخش:",
        kv_line("🏷", "جایزه", html.escape(result.prize_label or "—")),
        kv_line("🎁", "نوع", html.escape(type_label)),
    ]
    shown_value = prize_value_text(result.prize_type, result.prize_value)
    if shown_value is not None:
        lines.append(kv_line("📦", "مقدار", shown_value))
    if result.used_free_spin:
        lines.append(kv_line("🎟", "هزینه", "چرخش رایگان"))
    elif result.cost_points:
        lines.append(kv_line("🎟", "هزینه", f"{result.cost_points} امتیاز"))
    else:
        lines.append(kv_line("🎟", "هزینه", "رایگان"))
    lines.append(kv_line("⭐", "امتیاز باقی‌مانده", str(await _points(session, db_user))))
    if result.discount_code:
        lines.extend(
            [
                "",
                kv_line("🏷", "کد تخفیف", f"<code>{html.escape(result.discount_code)}</code>"),
                "در خرید بعدی از دکمه «کد تخفیف» استفاده کنید.",
            ]
        )
    if result.gift_id:
        lines.extend(["", WHEEL_GIFT_TEXT])
    body, can_spin = await _build_wheel_hub_text(session, db_user)
    markup = await _wheel_keyboard(session, can_spin=can_spin)
    if result.gift_id:
        markup = InlineKeyboardMarkup(inline_keyboard=[[GIFTS_BUTTON], *markup.inline_keyboard])
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("🎡 نتیجه چرخ شانس", "\n".join(lines) + "\n\n" + body),
            reply_markup=markup,
        )

@router.callback_query(F.data == "loy:discounts")
async def loyalty_discounts(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    await callback.answer()
    ents = await list_available_discounts(session, db_user.id, shop_id=current_shop_reseller_id())
    if not ents:
        body = "تخفیف فعالی ندارید.\nاز بخش جوایز یک تخفیف بازخرید کنید."
    else:
        lines = []
        for e in ents:
            exp = "بدون انقضا"
            if e.expires_at:
                exp = format_date(e.expires_at)
            max_d = (
                format_toman(int(e.max_discount_toman), get_settings().currency)
                if e.max_discount_toman is not None
                else "بدون سقف"
            )
            min_p = (
                format_toman(int(e.min_purchase_toman), get_settings().currency)
                if int(e.min_purchase_toman or 0) > 0
                else "—"
            )
            lines.append(
                "\n".join(
                    [
                        f"• <b>{to_fa_digits(e.percent)}٪</b> — کد: <code>{html.escape(e.code or '')}</code>",
                        f"  انقضا: {exp}",
                        f"  حداقل خرید: {min_p}",
                        f"  سقف تخفیف: {max_d}",
                    ]
                )
            )
        body = "\n\n".join(lines) + "\n\nدر صفحه پرداخت سفارش، کد را وارد کنید."
    ui = await get_all_settings(session)
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("🏷 تخفیف‌های من", body),
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[[kb.back_button(ui, "loy:home")]]),
            rich_message=discounts_rich(ents, get_settings().currency) if shows_rich(ui, CLUB) else None,
        )

@router.callback_query(F.data.startswith("loy:hist:"))
async def loyalty_history(callback: CallbackQuery, session: AsyncSession, db_user: BotUser):
    await callback.answer()
    try:
        page = int((callback.data or "loy:hist:0").split(":")[-1])
    except ValueError:
        page = 0
    page = max(0, page)
    limit = 8
    rows = await list_points_history(
        session, db_user.id, shop_id=current_shop_reseller_id(), limit=limit, offset=page * limit
    )
    await session.refresh(db_user)
    points = await _points(session, db_user)
    ui = await get_all_settings(session)
    page_kb = _hist_page_keyboard(page=page, has_more=len(rows) >= limit, include_back=True, ui=ui)
    if callback.message:
        await safe_edit_text(
            callback.message,
            format_message("📜 تاریخچه امتیاز", history_body(rows, points)),
            reply_markup=page_kb,
            rich_message=history_rich(rows, points) if shows_rich(ui, CLUB) else None,
        )

# ---------------------------------------------------------------------------
# Staff inline callbacks
# ---------------------------------------------------------------------------

async def _staff_scope_from_callback(
    session: AsyncSession,
    db_user: BotUser,
    *,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
) -> tuple[int | None, bool] | None:
    return await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )

@router.callback_query(F.data == "loyadm:tog:enabled")
async def staff_tog_enabled(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    scope_info = await _staff_scope_from_callback(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    scope, _ = scope_info
    cur = await get_setting(session, SETTING_LOYALTY_ENABLED, "1", reseller_id=scope)
    new_val = "0" if on(cur) else "1"
    await set_setting(session, SETTING_LOYALTY_ENABLED, new_val, reseller_id=scope)
    await callback.answer(feedback.SAVED)
    if callback.message:
        await safe_edit_text(
            callback.message,
            "تنظیمات باشگاه به‌روز شد.",
            reply_markup=_staff_settings_markup(enabled=new_val == "1", scope=scope),
        )

@router.callback_query(F.data == "loyadm:settings")
async def staff_settings_refresh(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    await callback.answer()
    scope_info = await _staff_scope_from_callback(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None or not callback.message:
        return
    scope, _ = scope_info
    enabled = await loyalty_enabled(session, reseller_id=scope)
    rate = await get_setting(
        session, SETTING_POINTS_TO_WALLET_RATE, "100", reseller_id=scope
    )
    body = "\n".join(
        [
            kv_line("🔘", "باشگاه", "فعال" if enabled else "غیرفعال"),
            kv_line("💱", "نرخ امتیاز→تومان", str(rate)),
        ]
    )
    await safe_edit_text(
        callback.message,
        format_message("⚙️ تنظیمات باشگاه", body),
        reply_markup=_staff_settings_markup(enabled=enabled, scope=scope),
    )

@router.callback_query(F.data == "loyadm:edit:rate")
async def staff_edit_rate_start(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    state: FSMContext,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    scope_info = await _staff_scope_from_callback(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    scope, _ = scope_info
    cur = await get_setting(
        session, SETTING_POINTS_TO_WALLET_RATE, "100", reseller_id=scope
    )
    await callback.answer()
    await state.set_state(LoyaltyManageStates.edit_wallet_rate)
    await state.update_data(
        _loy_edit_scope=scope if scope is not None else 0,
        _loy_edit_is_shop=1 if scope is not None else 0,
        _loy_edit_reseller_bot=1 if is_reseller_bot else 0,
        _loy_edit_owner=int(reseller_owner_id or 0),
    )
    from app.bot.nav_input import ask_text

    await ask_text(
        callback,
        state,
        prompt=f"نرخ فعلی: <code>{cur}</code>\nعدد جدید (تومان به‌ازای ۱ امتیاز) را بفرستید:",
        cancel_code="loy_stf",
        return_to="loyadm:settings",
        fsm_state=LoyaltyManageStates.edit_wallet_rate,
        edit=True,
    )

@router.callback_query(F.data.startswith("loyadm:rule:tog:"))
async def staff_rule_toggle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    scope_info = await _staff_scope_from_callback(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    scope, _ = scope_info
    try:
        rid = int((callback.data or "").split(":")[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    rule = await session.get(PointsRule, rid)
    if not rule or not _rule_in_scope(rule, scope):
        await callback.answer("این قانون در محدوده شما نیست", show_alert=True)
        return
    rule.enabled = not bool(rule.enabled)
    await session.commit()
    await callback.answer(feedback.SAVED)
    rules = await _scoped_rules(session, scope)
    if callback.message:
        await safe_edit_text(
            callback.message,
            "قوانین (لمس برای روشن/خاموش):",
            reply_markup=_staff_rules_markup(rules),
        )

@router.callback_query(F.data.startswith("loyadm:rew:tog:"))
async def staff_reward_toggle(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    scope_info = await _staff_scope_from_callback(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    scope, _ = scope_info
    try:
        rid = int((callback.data or "").split(":")[-1])
    except ValueError:
        await callback.answer(feedback.INVALID, show_alert=True)
        return
    reward = await session.get(LoyaltyReward, rid)
    if not reward or not _reward_in_scope(reward, scope):
        await callback.answer("این جایزه در محدوده شما نیست", show_alert=True)
        return
    reward.enabled = not bool(reward.enabled)
    await session.commit()
    await callback.answer(feedback.SAVED)
    rewards = await _scoped_rewards(session, scope)
    if callback.message:
        await safe_edit_text(
            callback.message,
            "جوایز (لمس برای روشن/خاموش):",
            reply_markup=_staff_rewards_markup(rewards),
        )

@router.callback_query(F.data == "loyadm:rules")
async def staff_rules_refresh(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    await callback.answer()
    scope_info = await _staff_scope_from_callback(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None or not callback.message:
        return
    scope, _ = scope_info
    rules = await _scoped_rules(session, scope)
    await safe_edit_text(
        callback.message,
        "قوانین (لمس برای روشن/خاموش):",
        reply_markup=_staff_rules_markup(rules),
    )

@router.callback_query(F.data == "loyadm:rewards")
async def staff_rewards_refresh(
    callback: CallbackQuery,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    await callback.answer()
    scope_info = await _staff_scope_from_callback(
        session,
        db_user,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
    if scope_info is None or not callback.message:
        return
    scope, _ = scope_info
    rewards = await _scoped_rewards(session, scope)
    await safe_edit_text(
        callback.message,
        "جوایز (لمس برای روشن/خاموش):",
        reply_markup=_staff_rewards_markup(rewards),
    )

@router.message(LoyaltyManageStates.edit_wallet_rate)
async def staff_save_wallet_rate(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    text = (message.text or "").strip()
    data = await state.get_data()
    shop = bool(data.get("_loy_edit_is_shop"))
    scope = int(data.get("_loy_edit_scope") or 0) if shop else None
    # Re-check ACL — never trust FSM alone
    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=bool(data.get("_loy_edit_reseller_bot")) or is_reseller_bot,
        reseller_owner_id=int(data.get("_loy_edit_owner") or 0) or reseller_owner_id,
    )
    if scope_info is None:
        await state.clear()
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    live_scope, can_tiers = scope_info
    if live_scope != scope:
        await state.clear()
        await message.answer("محدوده تنظیمات نامعتبر است.")
        return
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await state.clear()
        enabled = await loyalty_enabled(session, reseller_id=scope)
        rate_cur = await get_setting(
            session, SETTING_POINTS_TO_WALLET_RATE, "100", reseller_id=scope
        )
        body = "\n".join(
            [
                kv_line("🔘", "باشگاه", "فعال" if enabled else "غیرفعال"),
                kv_line("💱", "نرخ امتیاز→تومان", str(rate_cur)),
            ]
        )
        await _staff_loyalty_answer(
            message,
            session,
            db_user,
            format_message("⚙️ تنظیمات باشگاه", body),
            can_tiers=can_tiers,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
            content_inline=_staff_settings_markup(enabled=enabled, scope=scope),
        )
        return
    raw = text.replace(",", "").replace("٬", "").strip()
    try:
        rate = int(raw)
        if rate < 0:
            raise ValueError("neg")
    except ValueError:
        await message.answer(feedback.ENTER_VALID_NUMBER)
        return
    await set_setting(
        session, SETTING_POINTS_TO_WALLET_RATE, str(rate), reseller_id=scope
    )
    await state.clear()
    enabled = await loyalty_enabled(session, reseller_id=scope)
    await _staff_loyalty_answer(
        message,
        session,
        db_user,
        format_message(
            "⚙️ تنظیمات باشگاه",
            f"نرخ ذخیره شد: <b>{rate}</b>",
        ),
        can_tiers=can_tiers,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
        content_inline=_staff_settings_markup(enabled=enabled, scope=scope),
    )

@router.message(LoyaltyManageStates.edit_referral_text)
async def staff_save_referral_text(
    message: Message,
    state: FSMContext,
    session: AsyncSession,
    db_user: BotUser,
    is_reseller_bot: bool = False,
    reseller_owner_id: int | None = None,
):
    text = (message.text or "").strip()
    data = await state.get_data()
    shop = bool(data.get("_loy_edit_is_shop"))
    scope = int(data.get("_loy_edit_scope") or 0) if shop else None
    scope_info = await resolve_loyalty_manage_scope(
        session,
        db_user,
        is_reseller_bot=bool(data.get("_loy_edit_reseller_bot")) or is_reseller_bot,
        reseller_owner_id=int(data.get("_loy_edit_owner") or 0) or reseller_owner_id,
    )
    if scope_info is None:
        await state.clear()
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    live_scope, can_tiers = scope_info
    ui = await get_all_settings(session, reseller_id=live_scope or PLATFORM_SCOPE)
    if live_scope != scope:
        await state.clear()
        await message.answer("محدوده تنظیمات نامعتبر است.")
        return
    if scope is not None:
        from app.services.reseller_access import load_reseller_actor
        from app.services.resellers import has_bot_perm

        _, profile = await load_reseller_actor(
            session,
            db_user,
            is_reseller_bot=True,
            reseller_owner_id=live_scope,
        )
        if not profile or not has_bot_perm(profile, "shop_settings"):
            await state.clear()
            await message.answer(feedback.NO_SHOP_SETTINGS_ACCESS)
            return
    if kb.is_cancel_text(text):
        from app.bot.nav_input import try_legacy_cancel

        if await try_legacy_cancel(
            message,
            state,
            session,
            db_user,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        ):
            return
        await state.clear()
        await _staff_loyalty_answer(
            message,
            session,
            db_user,
            format_message(screen_title_html(ui, "a.loyalty"), feedback.CANCELLED_BACK_TO_HUB),
            can_tiers=can_tiers,
            is_reseller_bot=is_reseller_bot,
            reseller_owner_id=reseller_owner_id,
        )
        return
    if not text:
        await message.answer("متن خالی نباشد.")
        return
    from app.services.rich_text import pack_setting_from_message

    packed = pack_setting_from_message("referral_text", message)
    await set_setting(session, "referral_text", packed, reseller_id=scope)
    await state.clear()
    await _staff_loyalty_answer(
        message,
        session,
        db_user,
        format_message(screen_title_html(ui, "a.loyalty"), "متن دعوت ذخیره شد ✅"),
        can_tiers=can_tiers,
        is_reseller_bot=is_reseller_bot,
        reseller_owner_id=reseller_owner_id,
    )
