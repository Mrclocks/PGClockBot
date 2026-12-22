"""Inline hub keyboards and chrome-free present helpers (nav_mode=inline).

Pure-inline staff contract (see ``app.bot.nav_chrome``):
- ReplyKeyboard = level-0 only (user menu + one staff entry).
- Nested admin/reseller menus live on one edited inline panel.
- Never restore a reply submenu after cancel under inline mode.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage, Message

from app.bot.chat_cleanup import chat_key, note_throwaway, panel_from_edit, retire_panel, sweep_above
from app.bot.edit_mode import editable_screen
from app.bot.hub_entries import (
    ADMIN_CHANNELS,
    ADMIN_QUICK_LINKS,
    ADMIN_TRIAL_USERS,
    COMMAND_CENTER_SETTINGS_CALLBACK,
    SERVICE_SHOP_REVIEW,
    SHOP_COMMAND_CENTER,
    SHOP_QUICK_LINKS,
    SHOP_SEARCH,
    SHOP_STAFF_AUDIT,
    SHOP_TRIAL_USERS,
    HubEntry,
)
from app.bot.admin_menu_entries import (
    ADMIN_HOME_CALLBACK,
    APPEARANCE_CALLBACK,
    BACKUP,
    BACKUP_SETTINGS,
    BROADCAST_HUB_CALLBACK,
    CONNECTION_STATUS,
    EDIT_MODE,
    NEW_BROADCAST,
    ORDERS,
    RECEIPTS,
    SERVER_DOOR,
    SETTINGS_HUB_CALLBACK,
)
from app.bot.broadcast_entries import BROADCAST_HISTORY
from app.bot.keyboards import _ikb, _label_or, _t
from app.bot.pg_entries import PG_ADMINS, PG_HOSTS, PG_INBOUNDS
from app.bot.row_layout import arrange_buttons
from app.bot.list_pages import Page, page_of, pager_row
from app.bot.payg_review_entries import PAYG_REVIEW
from app.bot.plan_catalog_entries import OPEN_ADDONS_CALLBACK, OPEN_CATEGORIES_PREFIX
from app.bot.service_cleanup_entries import ADMIN_SERVICE_CLEANUP, SHOP_SERVICE_CLEANUP
from app.bot.trust_entries import ADMIN_TRUST, SHOP_TRUST
from app.bot.upkeep_entries import ADMIN_ORDER_PURGE, ADMIN_SERVER_TOOLS, SHOP_ORDER_PURGE
from app.bot.shop_marketing_entries import (
    ADMIN_DISCOUNT_RULES,
    ADMIN_DISCOUNTS,
    ADMIN_RANDOM_DISCOUNTS,
    ADMIN_REFERRAL_GIFTS,
    DISCOUNT_RULES_CALLBACK,
    DISCOUNTS_CALLBACK,
    FUNNEL_CALLBACK,
    RANDOM_DISCOUNTS_CALLBACK,
    REFERRAL_GIFTS_CALLBACK,
    SHOP_DISCOUNT_RULES_ACTION,
    SHOP_RANDOM_DISCOUNTS_ACTION,
    SHOP_REFERRAL_GIFTS_ACTION,
)
from app.services.resellers import has_bot_perm
from app.services.auto_renew_settings import offered_actions
from app.services.outage_settings import outage_policy
from app.services.service_list_status import INACTIVE_RENEW_STYLE_ID
from app.services.ticket_rules import ticket_rules
from app.bot.broadcast_segments import PLATFORM_LIST, TARGETED_LABEL
from app.bot.reseller_hub_groups import (
    RESELLER_HOME_CALLBACK,
    RESELLER_HOME_LAYOUT,
    back_callback_for,
    group_entries,
    home_entries,
    reseller_group,
)
from app.services.wallet_topup import DEFAULT_TOPUP_PRESETS, parse_topup_presets  # noqa: F401  (re-exported)

logger = logging.getLogger(__name__)

SERVICES_PAGE_SIZE = 10
SERVICES_LIST_CALLBACK = "svc:list"
SERVICES_SEARCH_CALLBACK = "svc:find"

SEARCH_SERVICES_TEXT = "🔍 جستجوی سرویس"
# «✏️ نام‌گذاری سرویس» on «⚙️ بیشتر»; the service id follows.
SERVICE_NAME_PREFIX = "svc:nm:"

# FSM keys for the single live nav panel (edit instead of spam).
NAV_PANEL_CHAT_KEY = "_nav_panel_chat_id"
NAV_PANEL_MSG_KEY = "_nav_panel_msg_id"

# Filler texts that must never be sent as standalone messages in inline mode.
FILLER_CHROME_TEXTS = frozenset(
    {
        "⌨️",
        "·",
        "📱",
        "⬇️",
        "⌨️ منوی اصلی",
        "⌨️ منوی فروشگاه",
        "⌨️ پشتیبانی",
        "⌨️ باشگاه مشتریان",
        "⌨️ درخواست نمایندگی",
        "⌨️ بکاپ",
        "⌨️ نمایندگان",
        "🏠 منوی اصلی",
        "پشتیبانی:",
        "تیکت:",
        "تیکت‌ها:",
    }
)


def is_filler_chrome_text(text: str | None) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if t in FILLER_CHROME_TEXTS:
        return True
    if t.startswith("⌨️"):
        return True
    return False


async def present_inline_only(
    message: Message,
    *,
    text: str,
    inline: InlineKeyboardMarkup | None,
    rich_message: InputRichMessage | None = None,
    text_inline: InlineKeyboardMarkup | None = None,
    **send_kw: Any,
) -> Message | None:
    """Present one content panel with inline markup — no reply-chrome follow-up.

    When ``message`` is bot-owned (typical ``callback.message``), **edit in place**
    so every inline tap updates the same bubble. User-authored messages (reply
    keyboard / first open) still get a single ``answer``. With ``rich_message`` the
    panel is that rich layout, and ``text`` only where Telegram refuses it, with
    ``text_inline`` as its keyboard when given (tabs the rich layout holds itself).
    """
    if is_bot_panel_message(message):
        if await _edit_panel(message, text, inline, rich_message, send_kw, text_inline):
            # A notice or record edited into a menu is a panel now, and goes when the screen moves on.
            panel_from_edit(message)
            await sweep_above(message)
            return message
        # Edit failed (deleted/too old) — fall through to one new panel.
    try:
        sent = await _send_panel(message, text, inline, rich_message, send_kw, text_inline)
    except Exception:
        logger.warning("present_inline_only failed", exc_info=True)
        return None
    await _show_as_the_panel(sent, inline)
    return sent


async def _edit_panel(
    message: Message,
    text: str,
    inline: InlineKeyboardMarkup | None,
    rich_message: InputRichMessage | None,
    send_kw: dict[str, Any],
    text_inline: InlineKeyboardMarkup | None = None,
) -> bool:
    if rich_message is not None and await _edit_rich_panel(message, inline, rich_message):
        return True
    return await safe_edit_inline(message, text, reply_markup=text_inline or inline, **send_kw)


async def _edit_rich_panel(
    message: Message, inline: InlineKeyboardMarkup | None, rich_message: InputRichMessage
) -> bool:
    """True when the panel shows the rich layout; False means try the text edit of the same message."""
    try:
        await message.edit_text(rich_message=rich_message, reply_markup=inline, parse_mode=None)
        return True
    except TelegramBadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return True
        logger.info("rich panel edit refused: %s", exc)
    except Exception:  # noqa: BLE001 - like safe_edit_inline, a panel edit must not crash the handler
        logger.warning("rich panel edit failed", exc_info=True)
    return False


async def _send_panel(
    message: Message,
    text: str,
    inline: InlineKeyboardMarkup | None,
    rich_message: InputRichMessage | None,
    send_kw: dict[str, Any],
    text_inline: InlineKeyboardMarkup | None = None,
) -> Message:
    """Only a definite refusal falls back to the text: after a timeout the rich panel may be shown."""
    if rich_message is not None:
        try:
            return await message.answer_rich(rich_message=rich_message, reply_markup=inline)
        except TelegramBadRequest:
            logger.warning("rich panel refused; sending the text", exc_info=True)
    return await message.answer(text, reply_markup=text_inline or inline, **send_kw)


async def _show_as_the_panel(sent: Message | None, markup: Any) -> None:
    """A freshly sent panel is throwaway itself and clears the throwaway messages above it."""
    if sent is None:
        return
    note_throwaway(sent, reply_markup=markup)
    await sweep_above(sent)


async def safe_edit_inline(
    message: Message,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
    **send_kw: Any,
) -> bool:
    """Edit in place; on failure answer a short notice (no spam send of full hub)."""
    try:
        await message.edit_text(text, reply_markup=reply_markup, **send_kw)
        return True
    except TelegramBadRequest as e:
        if "message is not modified" in str(e).lower():
            return True
        logger.info("safe_edit_inline: %s", e)
        return False
    except Exception:
        logger.warning("safe_edit_inline failed", exc_info=True)
        return False


def is_bot_panel_message(message: Message | None) -> bool:
    """True when ``message`` is a bot-owned chat message (e.g. callback.message)."""
    if message is None:
        return False
    fu = getattr(message, "from_user", None)
    if fu is None:
        return False
    # Strict True — MagicMock.is_bot must not count as bot-owned.
    return getattr(fu, "is_bot", False) is True


async def remember_nav_panel(state: FSMContext | None, message: Message | None) -> None:
    if state is None or message is None:
        return
    chat = getattr(message, "chat", None)
    chat_id = getattr(chat, "id", None)
    msg_id = getattr(message, "message_id", None)
    if chat_id is None or msg_id is None:
        return
    await state.update_data(
        **{NAV_PANEL_CHAT_KEY: int(chat_id), NAV_PANEL_MSG_KEY: int(msg_id)}
    )


async def clear_nav_panel(state: FSMContext | None) -> None:
    if state is None:
        return
    await state.update_data(**{NAV_PANEL_CHAT_KEY: None, NAV_PANEL_MSG_KEY: None})


def panel_is_still_live(message: Message, tracked_msg_id: int | None) -> bool:
    """True when the tracked panel is still the bottom content bubble.

    Telegram assigns increasing ``message_id`` values. A reply-keyboard tap
    is always one id after the previous message, so we allow
    ``cur <= tracked + 1`` (the tap itself). Any *intervening* message
    (bot notice, preview chrome, another user line) makes ``cur`` larger
    — editing then would bury the result; callers must resend at the
    bottom instead.

    Inline taps on the panel bubble use ``is_bot_panel_message`` and edit
    that message directly; they do not depend on this helper.
    """
    if tracked_msg_id is None:
        return False
    cur = getattr(message, "message_id", None)
    if cur is None:
        return False
    try:
        # tracked: panel; tracked+1: immediate reply-KB tap with nothing else.
        return int(cur) <= int(tracked_msg_id) + 1
    except (TypeError, ValueError):
        return False


async def present_nav_panel(
    message: Message,
    *,
    text: str,
    inline: InlineKeyboardMarkup | None,
    state: FSMContext | None = None,
    prefer_edit: bool = True,
    rich_message: InputRichMessage | None = None,
    text_inline: InlineKeyboardMarkup | None = None,
    **send_kw: Any,
) -> Message | None:
    """One live panel: edit when acting on that bubble; else answer at bottom.

    - Bot-owned ``callback.message`` → always edit that message (same-bubble action).
    - Reply-keyboard / later user message → edit tracked panel only while
      ``panel_is_still_live`` (immediate tap, no intervening chat); otherwise
      clear the tracker and send a fresh panel at the bottom.

    With ``rich_message`` the panel is that rich layout, and ``text`` only where Telegram refuses it;
    ``text_inline``, when given, is the keyboard of that text version (tabs the rich layout holds itself).
    """
    if prefer_edit and is_bot_panel_message(message):
        if await _edit_panel(message, text, inline, rich_message, send_kw, text_inline):
            panel_from_edit(message)
            await remember_nav_panel(state, message)
            await sweep_above(message)
            return message
    stale_panel: int | None = None
    if prefer_edit and state is not None and message.bot is not None:
        data = await state.get_data()
        chat_id = data.get(NAV_PANEL_CHAT_KEY)
        msg_id = data.get(NAV_PANEL_MSG_KEY)
        cur_chat = getattr(getattr(message, "chat", None), "id", None)
        if (
            chat_id
            and msg_id
            and cur_chat is not None
            and int(chat_id) == int(cur_chat)
            and panel_is_still_live(message, int(msg_id))
        ):
            panel = _TrackedPanel(chat_id=int(chat_id), message_id=int(msg_id))
            if await _edit_tracked_panel(message, panel, text, inline, rich_message, send_kw, text_inline):
                await sweep_above(message, panel_id=panel.message_id)
                return None
        elif msg_id and not panel_is_still_live(message, int(msg_id) if msg_id else None):
            # Stale tracked panel — drop it so we do not keep editing history, and remove it once the new one shows.
            await clear_nav_panel(state)
            if chat_id and cur_chat is not None and int(chat_id) == int(cur_chat):
                stale_panel = int(msg_id)
    # Force a real send even if message is bot-owned (edit already failed above).
    try:
        sent = await _send_panel(message, text, inline, rich_message, send_kw, text_inline)
    except Exception:
        logger.warning("present_nav_panel answer failed", exc_info=True)
        sent = None
    await remember_nav_panel(state, sent)
    await _show_as_the_panel(sent, inline)
    if sent is not None and stale_panel is not None and stale_panel != int(sent.message_id):
        await retire_panel(sent.bot, chat_key(sent), stale_panel)
    return sent


@dataclass(frozen=True, slots=True)
class _TrackedPanel:
    chat_id: int
    message_id: int


async def _edit_tracked_panel(
    message: Message,
    panel: _TrackedPanel,
    text: str,
    inline: InlineKeyboardMarkup | None,
    rich_message: InputRichMessage | None,
    send_kw: dict[str, Any],
    text_inline: InlineKeyboardMarkup | None = None,
) -> bool:
    """True when the tracked panel now shows this screen: the rich layout first, then the text."""
    attempts: list[dict[str, Any]] = []
    if rich_message is not None:
        attempts.append({"rich_message": rich_message, "parse_mode": None, "reply_markup": inline})
    attempts.append({"text": text, "reply_markup": text_inline or inline, **send_kw})
    for content in attempts:
        try:
            await message.bot.edit_message_text(chat_id=panel.chat_id, message_id=panel.message_id, **content)
            return True
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc).lower():
                return True
            logger.info("present_nav_panel tracked edit refused: %s", exc)
        except Exception:  # noqa: BLE001 - a panel edit must not crash the handler; a new panel is sent instead
            logger.info("present_nav_panel tracked edit failed", exc_info=True)
    return False


def with_inline_back(
    markup: InlineKeyboardMarkup | None,
    ui: dict | None,
    back_callback: str,
) -> InlineKeyboardMarkup:
    """Append a single Back row unless the same callback is already last."""
    rows: list[list[InlineKeyboardButton]] = (
        [list(r) for r in markup.inline_keyboard] if markup else []
    )
    if rows:
        last = rows[-1]
        if any(getattr(b, "callback_data", None) == back_callback for b in last):
            return InlineKeyboardMarkup(inline_keyboard=rows)
    rows.append(_hub_back_row(ui, callback_data=back_callback))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def wallet_topup_presets_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Preset amounts + custom + back (Wave C)."""
    from app.services.formatting import format_toman

    presets = parse_topup_presets(ui)
    buttons = [
        _ikb(
            format_toman(n),
            callback_data=f"nv:w:amt:{n}",
            ui=ui,
            style_id="wallet_topup", style_fallback="primary",
        )
        for n in presets[:8]
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(buttons), 2):
        rows.append(buttons[i : i + 2])
    rows.append(
        [
            _ikb(
                "✍ مبلغ دیگر",
                callback_data="nv:w:amt:custom",
                ui=ui,
                style_id="wallet_topup", style_fallback="primary",
            )
        ]
    )
    rows.append(
        [
            _ikb(
                _t(ui, "btn_back") or "⬅️ بازگشت",
                callback_data="nv:w:home",
                ui=ui,
                label_key="btn_back",
                style_id="back",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def topup_methods_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Inline top-up pay methods using existing ``wtop:*`` callbacks.

    Built without importing ``reply_keyboards`` (avoids circular import via
    ``keyboards`` ↔ ``reply_keyboards``).
    """
    from app.services.users import on

    # flag, label_key, callback, style_key — same set as _topup_method_entries
    methods = (
        ("pay_card_enabled", "btn_pay_card", "wtop:card", "topup_card"),
        ("pay_gateway_enabled", "btn_pay_gateway", "wtop:gateway", "topup_gateway"),
        ("pay_psp_enabled", "btn_pay_psp", "wtop:psp", "topup_psp"),
        ("pay_bbc_enabled", "btn_pay_bbc", "wtop:bbc", "topup_bbc"),
        ("pay_cardpay_enabled", "btn_pay_cardpay", "wtop:cardpay", "topup_cardpay"),
        ("pay_crypto_enabled", "btn_pay_crypto", "wtop:crypto", "topup_crypto"),
    )
    rows: list[list[InlineKeyboardButton]] = []
    for flag, label_key, cb, style_key in methods:
        if not on(_t(ui, flag)):
            continue
        rows.append(
            [
                _ikb(
                    _t(ui, label_key),
                    callback_data=cb,
                    ui=ui,
                    label_key=label_key,
                    style_id=style_key, style_fallback="primary",
                )
            ]
        )
    rows.append(
        [
            _ikb(
                _t(ui, "btn_back") or "⬅️ بازگشت",
                callback_data="nv:w:topup",
                ui=ui,
                label_key="btn_back",
                style_id="back",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen("c.wallet")
def wallet_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    rows = [
        [
            _ikb(
                _t(ui, "btn_wallet_topup") or "➕ شارژ",
                callback_data="nv:w:topup",
                ui=ui,
                label_key="btn_wallet_topup",
                style_id="wallet_topup", style_fallback="primary",
            ),
            _ikb(
                _t(ui, "btn_wallet_tx") or "📜 تراکنش‌ها",
                callback_data="nv:w:tx",
                ui=ui,
                label_key="btn_wallet_tx",
                style_id="wallet_tx",
            ),
        ],
    ]
    rows = arrange_buttons(rows, ui)
    rows.append(
        [
            _ikb(
                _t(ui, "btn_back") or "⬅️ بازگشت",
                callback_data="menu:home",
                ui=ui,
                label_key="btn_back",
                style_id="back",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen("c.support")
def support_hub_keyboard(
    ui: dict | None = None,
    *,
    contact_rows: list[list[InlineKeyboardButton]] | None = None,
    show_faq: bool = False,
) -> InlineKeyboardMarkup:
    """Support hub; ``show_faq`` puts «سوالات متداول» first when the shop has questions."""
    rows: list[list[InlineKeyboardButton]] = []
    if show_faq:
        rows.append(
            [
                _ikb(
                    _t(ui, "btn_faq") or "❓ سوالات متداول",
                    callback_data="faq:l",
                    ui=ui,
                    label_key="btn_faq",
                    style_id="faq",
                )
            ]
        )
    ticket_row = [
        _ikb(
            _t(ui, "btn_support_list") or "📋 تیکت‌های من",
            callback_data="nv:s:list",
            ui=ui,
            label_key="btn_support_list",
            style_id="support_list",
        ),
    ]
    if ticket_rules(ui or {}).accepts_new:
        ticket_row.insert(0, _ikb(
            _t(ui, "btn_support_new") or "✉️ تیکت جدید",
            callback_data="nv:s:new",
            ui=ui,
            label_key="btn_support_new",
            style_id="support_new", style_fallback="primary",
        ))
    rows.append(ticket_row)
    if outage_policy(ui or {}).enabled:
        rows.append([
            _ikb(
                _t(ui, "btn_outage_report") or "🚨 گزارش قطعی",
                callback_data="otg:s",
                ui=ui,
                label_key="btn_outage_report",
                style_id="outage_report",
            )
        ])
    rows = arrange_buttons(rows, ui)
    if contact_rows:
        rows.extend(contact_rows)
    rows.append(
        [
            _ikb(
                _t(ui, "btn_back") or "⬅️ بازگشت",
                callback_data="menu:home",
                ui=ui,
                label_key="btn_back",
                style_id="back",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen("c.loyalty")
def loyalty_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Inline club hub from loyalty_submenu_order (same labels as reply submenu)."""
    from app.bot.reply_keyboards import (
        REPLY_ACTION_LOY_HISTORY,
        REPLY_ACTION_LOY_POINTS,
        REPLY_ACTION_LOY_REFERRAL,
        REPLY_ACTION_LOY_REWARDS,
        REPLY_ACTION_LOY_WHEEL,
        _loyalty_submenu_entries,
    )

    cb_map = {
        REPLY_ACTION_LOY_REFERRAL: "nv:loy:ref",
        REPLY_ACTION_LOY_POINTS: "nv:loy:pts",
        REPLY_ACTION_LOY_REWARDS: "nv:loy:rew",
        REPLY_ACTION_LOY_WHEEL: "nv:loy:wheel",
        REPLY_ACTION_LOY_HISTORY: "nv:loy:hist",
    }
    style_map = {
        REPLY_ACTION_LOY_REFERRAL: "loy_referral",
        REPLY_ACTION_LOY_POINTS: "loy_points",
        REPLY_ACTION_LOY_REWARDS: "loy_rewards",
        REPLY_ACTION_LOY_WHEEL: "loy_wheel",
        REPLY_ACTION_LOY_HISTORY: "loy_history",
    }
    keyed = [
        (
            key,
            _ikb(
                text,
                callback_data=cb_map[key],
                ui=ui,
                action=key,
                style_id=style_map[key], style_fallback="primary",
            ),
        )
        for key, text in _loyalty_submenu_entries(ui)
        if key in cb_map
    ]
    # Keyed by the items of ``loyalty_submenu_order``: the editor's order is that web setting.
    actions = {id(button): key for key, button in keyed}
    rows = arrange_buttons(_pairs([button for _key, button in keyed]), ui, key=lambda button: actions.get(id(button)))
    rows.append(
        [
            _ikb(
                _t(ui, "btn_back") or "⬅️ بازگشت",
                callback_data="menu:home",
                ui=ui,
                label_key="btn_back",
                style_id="back",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _hub_entry_button(ui: dict | None, entry: HubEntry, *, badge: int = 0) -> InlineKeyboardButton:
    """A hub leaf whose label and color come from settings, like the other hub buttons."""
    from app.services.admin_counters import with_badge

    return _ikb(
        with_badge(_label_or(ui, entry.label_key, entry.fallback), badge),
        callback_data=entry.callback,
        ui=ui,
        label_key=entry.label_key,
        style_id=entry.style_id,
    )


def _hub_back_row(
    ui: dict | None, *, callback_data: str
) -> list[InlineKeyboardButton]:
    return [
        _ikb(
            _t(ui, "btn_back") or "⬅️ بازگشت",
            callback_data=callback_data,
            ui=ui,
            label_key="btn_back",
            style_id="back",
        )
    ]


def _pack_hub_keyboard(
    buttons: list[InlineKeyboardButton],
    ui: dict | None,
    *,
    back_callback: str,
    lead: InlineKeyboardButton | None = None,
) -> InlineKeyboardMarkup:
    """The hub's buttons two to a row; ``lead``, the screen's main action, alone on the first row."""
    rows = arrange_buttons(_lead_then_pairs(lead, buttons), ui)
    rows.append(_hub_back_row(ui, callback_data=back_callback))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _lead_then_pairs(
    lead: InlineKeyboardButton | None, buttons: list[InlineKeyboardButton]
) -> list[list[InlineKeyboardButton]]:
    """Every screen has one layout: its main action alone and full width on top, the rest in pairs."""
    return [[lead], *_pairs(buttons)] if lead is not None else _pairs(buttons)


def _take_lead(buttons: list[InlineKeyboardButton], callback: str) -> InlineKeyboardButton | None:
    """Remove and return the button opening ``callback`` (None when this person does not have it)."""
    for index, button in enumerate(buttons):
        if button.callback_data == callback:
            return buttons.pop(index)
    return None


def _pairs(buttons: list[InlineKeyboardButton]) -> list[list[InlineKeyboardButton]]:
    """The default hub rows: two buttons side by side."""
    return [buttons[i : i + 2] for i in range(0, len(buttons), 2)]


def queue_shortcut_row(
    ui: dict | None,
    *,
    payments: int = 0,
    tickets: int = 0,
    cancellations: int = 0,
    deliveries: int = 0,
    payments_cb: str = "adm:payments",
    tickets_cb: str = "adm:tickets",
    cancellations_cb: str = "adm:cancellations",
    deliveries_cb: str = "stk:l:0",
) -> list[InlineKeyboardButton]:
    """Non-zero queue counts → danger shortcuts (side by side)."""
    from app.services.admin_counters import with_badge

    row: list[InlineKeyboardButton] = []
    if int(payments or 0) > 0:
        row.append(
            _ikb(
                with_badge("🧾 رسید", payments),
                callback_data=payments_cb,
                ui=ui,
                style_id="reject", style_fallback="danger",
            )
        )
    if int(tickets or 0) > 0:
        row.append(
            _ikb(
                with_badge("🎫 تیکت", tickets),
                callback_data=tickets_cb,
                ui=ui,
                style_id="reject", style_fallback="danger",
            )
        )
    if int(cancellations or 0) > 0:
        row.append(
            _ikb(
                with_badge("📝 لغو", cancellations),
                callback_data=cancellations_cb,
                ui=ui,
                style_id="reject", style_fallback="danger",
            )
        )
    if int(deliveries or 0) > 0:
        row.append(
            _ikb(
                with_badge("⚠️ تحویل", deliveries),
                callback_data=deliveries_cb,
                ui=ui,
                style_id="reject", style_fallback="danger",
            )
        )
    return row


@editable_screen("a.marketing")
def admin_marketing_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """«🎁 تخفیف و جوایز»: discount and gift codes, cashback and the customer club."""
    from app.bot.marketing_panels import (
        CASHBACK_PANEL_CALLBACK,
        GIFT_PANEL_CALLBACK,
    )

    from app.bot.reply_keyboards import (
        REPLY_ACTION_ADMIN_LOYALTY,
        _reply_admin_marketing_entries,
    )

    cb_map = {
        REPLY_ACTION_ADMIN_LOYALTY: "nv:adm:loy",
    }
    club = [
        _ikb(
            text,
            callback_data=cb_map[key],
            ui=ui,
            action=key,
            style_id=key,
        )
        for key, text in _reply_admin_marketing_entries(ui)
        if key in cb_map
    ]
    buttons = [
        _hub_entry_button(ui, ADMIN_DISCOUNTS),
        _hub_entry_button(ui, ADMIN_RANDOM_DISCOUNTS),
        _hub_entry_button(ui, ADMIN_DISCOUNT_RULES),
        _ikb(
                _t(ui, "btn_adm_gift_codes"),
                callback_data=GIFT_PANEL_CALLBACK,
                ui=ui,
                label_key="btn_adm_gift_codes",
                style_id="adm_gift_codes",
            ),
        _ikb(
                _t(ui, "btn_adm_cashback"),
                callback_data=CASHBACK_PANEL_CALLBACK,
                ui=ui,
                label_key="btn_adm_cashback",
                style_id="adm_cashback",
            ),
        _hub_entry_button(ui, ADMIN_REFERRAL_GIFTS),
        *club,
    ]
    return _pack_hub_keyboard(buttons, ui, back_callback=ADMIN_HOME_CALLBACK)


@editable_screen("a.pg")
def pg_hub_keyboard(
    ui: dict | None = None,
    *,
    features: frozenset[str] | set[str] | None = None,
    can_create_user: bool = True,
    can_list_users: bool = True,
    back_callback: str = ADMIN_HOME_CALLBACK,
    owner: bool = False,
) -> InlineKeyboardMarkup:
    """PG feature hub — leaf buttons reuse ``adm:pg:*``.

    For the owner (``owner``) it is «🖥 سرور و اتصال» under settings, with the connection status first.
    Shops get the PG buttons only. The outage board lives in the owner's «🎧 پشتیبانی».
    """
    from app.bot.reply_keyboards import (
        REPLY_ACTION_PG_CREATE,
        REPLY_ACTION_PG_GROUP,
        REPLY_ACTION_PG_NODES,
        REPLY_ACTION_PG_SEARCH,
        REPLY_ACTION_PG_STATS,
        REPLY_ACTION_PG_TEMPLATE,
        REPLY_ACTION_PG_USERS,
        _pg_submenu_entries,
    )

    cb_map = {
        REPLY_ACTION_PG_STATS: "adm:pg:stats",
        REPLY_ACTION_PG_USERS: "adm:pg:users",
        REPLY_ACTION_PG_CREATE: "adm:pg:create",
        REPLY_ACTION_PG_SEARCH: "adm:pg:search",
        REPLY_ACTION_PG_NODES: "adm:pg:nodes",
        REPLY_ACTION_PG_GROUP: "adm:pg:group",
        REPLY_ACTION_PG_TEMPLATE: "adm:pg:template",
    }
    buttons = [
        _ikb(
            text,
            callback_data=cb_map[key],
            ui=ui,
            action=key,
            style_id=key, style_fallback="primary",
        )
        for key, text in _pg_submenu_entries(
            ui, features=features, can_create_user=can_create_user, can_list_users=can_list_users
        )
        if key in cb_map
    ]
    if features is None or "pg_hosts" in features:
        buttons.append(_hub_entry_button(ui, PG_HOSTS))
    if features is None or "pg_inbounds" in features:
        buttons.append(_hub_entry_button(ui, PG_INBOUNDS))
    # Owner-only page: shown only when the actor's own feature set includes it, never for an unfiltered hub.
    if features is not None and "pg_admins" in features:
        buttons.append(_hub_entry_button(ui, PG_ADMINS))
    lead = _hub_entry_button(ui, CONNECTION_STATUS) if owner else None
    return _pack_hub_keyboard(buttons, ui, back_callback=back_callback, lead=lead)


@editable_screen("a.loyalty")
def admin_loyalty_manage_hub_keyboard(
    ui: dict | None = None,
    *,
    include_tiers: bool = True,
    back_callback: str = "nv:adm:marketing",
) -> InlineKeyboardMarkup:
    from app.bot.reply_keyboards import (
        REPLY_ACTION_ADM_LOY_OVERVIEW,
        REPLY_ACTION_ADM_LOY_REF_TEXT,
        REPLY_ACTION_ADM_LOY_REWARDS,
        REPLY_ACTION_ADM_LOY_RULES,
        REPLY_ACTION_ADM_LOY_SETTINGS,
        REPLY_ACTION_ADM_LOY_TIERS,
        _admin_loyalty_submenu_entries,
    )

    cb_map = {
        REPLY_ACTION_ADM_LOY_OVERVIEW: "nv:adm:loy:overview",
        REPLY_ACTION_ADM_LOY_RULES: "nv:adm:loy:rules",
        REPLY_ACTION_ADM_LOY_REWARDS: "nv:adm:loy:rewards",
        REPLY_ACTION_ADM_LOY_TIERS: "nv:adm:loy:tiers",
        REPLY_ACTION_ADM_LOY_SETTINGS: "nv:adm:loy:settings",
        REPLY_ACTION_ADM_LOY_REF_TEXT: "nv:adm:loy:reftext",
    }
    buttons = [
        _ikb(
            text,
            callback_data=cb_map[key],
            ui=ui,
            action=key,
            style_id=key, style_fallback="primary",
        )
        for key, text in _admin_loyalty_submenu_entries(
            ui, include_tiers=include_tiers
        )
        if key in cb_map
    ]
    return _pack_hub_keyboard(buttons, ui, back_callback=back_callback)


def _reseller_entry_buttons(
    entries: list[tuple[str, str]], ui: dict | None, badge_for: dict[str, int]
) -> list[InlineKeyboardButton]:
    from app.bot.handlers.cashback_tools import SHOP_CASHBACK_PANEL_CALLBACK
    from app.bot.handlers.child_pricing_bot import PANEL_CALLBACK as CHILD_PRICING_HUB
    from app.bot.marketing_panels import SHOP_CAMPAIGN_PANEL_CALLBACK, SHOP_GIFT_PANEL_CALLBACK
    from app.bot.handlers.shop_broadcast import CB_HUB as SHOP_BROADCAST_HUB
    from app.services.admin_counters import with_badge

    # Dedicated leaf callbacks stay off the generic ``nv:res:ra:*`` soft path (like broadcast).
    dedicated = {
        "res_broadcast": SHOP_BROADCAST_HUB,
        "res_cashback": SHOP_CASHBACK_PANEL_CALLBACK,
        "res_child_pricing": CHILD_PRICING_HUB,
        "res_gift_codes": SHOP_GIFT_PANEL_CALLBACK,
        "res_campaigns": SHOP_CAMPAIGN_PANEL_CALLBACK,
        "res_discounts": DISCOUNTS_CALLBACK,
        "res_funnel": FUNNEL_CALLBACK,
        SHOP_REFERRAL_GIFTS_ACTION: REFERRAL_GIFTS_CALLBACK,
        SHOP_RANDOM_DISCOUNTS_ACTION: RANDOM_DISCOUNTS_CALLBACK,
        SHOP_DISCOUNT_RULES_ACTION: DISCOUNT_RULES_CALLBACK,
    }
    buttons: list[InlineKeyboardButton] = []
    for key, text in entries:
        callback = dedicated.get(key) or f"nv:res:ra:{key}"
        buttons.append(
            _ikb(
                with_badge(text, badge_for.get(key, 0)),
                callback_data=callback,
                ui=ui,
                action=key,
                style_id=key,
            )
        )
    return buttons


@editable_screen("r.broadcast")
def shop_broadcast_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    from app.bot.handlers.shop_broadcast import _hub_keyboard

    return _hub_keyboard(ui or {})


def _reseller_group_extras(group_id: str, profile, ui: dict | None) -> list[InlineKeyboardButton]:
    """Group buttons that are not hub entries: shop tools gated by their own permission, or open to all staff."""
    extras: list[InlineKeyboardButton] = []
    if group_id == "customers":
        if has_bot_perm(profile, "trial_users"):
            extras.append(_hub_entry_button(ui, SHOP_TRIAL_USERS))
        if has_bot_perm(profile, "service_cleanup"):
            extras.append(_hub_entry_button(ui, SHOP_SERVICE_CLEANUP))
        if has_bot_perm(profile, "payments"):
            extras.append(_hub_entry_button(ui, SHOP_TRUST))
    elif group_id == "sales" and has_bot_perm(profile, "orders_purge"):
        extras.append(_hub_entry_button(ui, SHOP_ORDER_PURGE))
    elif group_id == "reports":
        extras.append(_hub_entry_button(ui, SHOP_STAFF_AUDIT))
    elif group_id == "account":
        extras.append(_hub_entry_button(ui, SHOP_QUICK_LINKS))
    return extras


def _reseller_home_doors(
    entries: list[tuple[str, str]], profile, ui: dict | None, badges: dict[str, int]
) -> list[InlineKeyboardButton]:
    """The panel home doors in ``RESELLER_HOME_LAYOUT`` order; a group without a permitted entry is left out.

    ``badges`` holds the open work of a group (by group id) or of a home entry (by action).
    """
    from app.services.admin_counters import with_badge

    direct = dict(home_entries(entries))
    doors: list[InlineKeyboardButton] = []
    for item in RESELLER_HOME_LAYOUT:
        group = reseller_group(item.removeprefix("grp:")) if item.startswith("grp:") else None
        if group is None:
            if item in direct:
                doors.extend(_reseller_entry_buttons([(item, direct[item])], ui, badges))
            continue
        if group_entries(group, entries) or _reseller_group_extras(group.id, profile, ui):
            doors.append(
                _ikb(
                    with_badge(_t(ui, group.label_key), badges.get(group.id, 0)),
                    callback_data=group.callback,
                    ui=ui,
                    label_key=group.label_key,
                    style_id=group.label_key.removeprefix("btn_"),
                )
            )
    return doors


@editable_screen("r.home")
def reseller_manage_hub_keyboard(
    profile,
    ui: dict | None = None,
    *,
    can_add_representative: bool = False,
    show_owner_creds: bool = False,
    pending_payments: int = 0,
    pending_tickets: int = 0,
    pending_cancellations: int = 0,
    pending_deliveries: int = 0,
) -> InlineKeyboardMarkup:
    """Shop panel home: queue shortcuts, search, then the groups and direct entries this person may open."""
    from app.bot.reply_keyboards import _reseller_submenu_entries

    entries = _reseller_submenu_entries(
        profile,
        can_add_representative=can_add_representative,
        show_owner_creds=show_owner_creds,
        ui=ui,
    )
    badges = {"res_tickets": pending_tickets, "sales": pending_payments + pending_deliveries + pending_cancellations}
    doors = _reseller_home_doors(entries, profile, ui, badges)
    rows: list[list[InlineKeyboardButton]] = []
    shortcuts = queue_shortcut_row(
        ui,
        payments=pending_payments,
        tickets=pending_tickets,
        cancellations=pending_cancellations,
        deliveries=pending_deliveries,
        payments_cb="res:payments",
        tickets_cb="res:tickets",
        cancellations_cb="res:cancellations",
    )
    if shortcuts:
        rows.append(shortcuts)
    # Search and the command center on top, like the admin panel, then the doors in pairs.
    tools = [_hub_entry_button(ui, SHOP_SEARCH), _hub_entry_button(ui, SHOP_COMMAND_CENTER)]
    rows.extend(arrange_buttons([tools, *_pairs(doors)], ui))
    rows.append(_hub_back_row(ui, callback_data="menu:home"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen(lambda group_id, *_a, **_kw: f"r.{group_id}")
def reseller_group_hub_keyboard(
    group_id: str,
    profile,
    ui: dict | None = None,
    *,
    can_add_representative: bool = False,
    show_owner_creds: bool = False,
    pending_payments: int = 0,
    pending_tickets: int = 0,
    pending_deliveries: int = 0,
) -> InlineKeyboardMarkup:
    """One shop panel group; «بازگشت» returns to the panel home."""
    from app.bot.reply_keyboards import _reseller_submenu_entries

    group = reseller_group(group_id)
    entries = _reseller_submenu_entries(
        profile,
        can_add_representative=can_add_representative,
        show_owner_creds=show_owner_creds,
        ui=ui,
    )
    shown = group_entries(group, entries) if group else []
    badge_for = {"res_payments": pending_payments, "res_tickets": pending_tickets, "res_orders": pending_deliveries}
    buttons = [*_reseller_entry_buttons(shown, ui, badge_for), *_reseller_group_extras(group_id, profile, ui)]
    return _pack_hub_keyboard(buttons, ui, back_callback=RESELLER_HOME_CALLBACK)


def reseller_access_card_keyboard(
    profile, ui: dict | None = None
) -> InlineKeyboardMarkup:
    """Links under the access card plus «بازگشت» to the screen that lists it."""
    from app.services.pg_admin_subscription import is_subscription_plan

    rows: list[list[InlineKeyboardButton]] = []
    if profile.bot_username:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"باز کردن @{profile.bot_username}",
                    url=f"https://t.me/{profile.bot_username}",
                )
            ]
        )
    plan = getattr(profile, "plan", None)
    if plan is not None and is_subscription_plan(plan):
        rows.append(
            [InlineKeyboardButton(text="🔄 تمدید سرویس", callback_data="res:renew")]
        )
    # «حساب من» on a shop bot; the platform bot sends that callback to its one shop owner screen.
    rows.append(_hub_back_row(ui, callback_data=back_callback_for("reseller_creds")))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def reseller_main_bot_hub_keyboard(
    profile,
    ui: dict | None = None,
    *,
    show_pg: bool = False,
) -> InlineKeyboardMarkup:
    """Shop owner hub on the platform bot: access card, PasarGuard and capacity."""
    from app.bot.keyboards import REPLY_ACTION_ADMIN_PG, REPLY_ACTION_CREDS
    from app.bot.reply_keyboards import _reseller_capacity_entries

    buttons = [
        _ikb(
            _t(ui, "btn_reseller_creds") or "🔑 اطلاعات ورود",
            callback_data=f"nv:res:ra:{REPLY_ACTION_CREDS}",
            ui=ui,
            action=REPLY_ACTION_CREDS,
            style_id=REPLY_ACTION_CREDS,
        )
    ]
    if show_pg:
        buttons.append(
            _ikb(
                _t(ui, "btn_adm_pg"),
                callback_data="nv:adm:pg",
                ui=ui,
                action=REPLY_ACTION_ADMIN_PG,
                style_id=REPLY_ACTION_ADMIN_PG,
            )
        )
    buttons.extend(
        _ikb(
            text,
            callback_data=f"nv:res:ra:{key}",
            ui=ui,
            action=key,
            style_id=key,
        )
        for key, text in _reseller_capacity_entries(profile, ui)
    )
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append(_hub_back_row(ui, callback_data="menu:home"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ── Wave E: admin / reseller leaf hubs ─────────────────────────────────────


@editable_screen("a.users")
def admin_users_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Find and list customers, and the trial users; tickets live in «🎧 پشتیبانی» on the home."""
    from app.bot.reply_keyboards import (
        REPLY_ACTION_ADM_USERS_LIST,
        REPLY_ACTION_ADM_USERS_SEARCH,
        _admin_users_submenu_entries,
    )

    cb_map = {
        REPLY_ACTION_ADM_USERS_LIST: "adm:users:list:0",
        REPLY_ACTION_ADM_USERS_SEARCH: "adm:users:search",
    }
    buttons = [
        _ikb(
            text,
            callback_data=cb_map[key],
            ui=ui,
            action=key,
            style_id=key, style_fallback="primary",
        )
        for key, text in _admin_users_submenu_entries(ui)
        if key in cb_map
    ]
    # Search leads: finding one customer is what the owner opens this screen for most.
    lead = _take_lead(buttons, "adm:users:search")
    buttons[1:1] = [_hub_entry_button(ui, ADMIN_TRUST), _hub_entry_button(ui, ADMIN_TRIAL_USERS)]
    return _pack_hub_keyboard(buttons, ui, back_callback=ADMIN_HOME_CALLBACK, lead=lead)


@editable_screen("a.resellers")
def admin_resellers_hub_keyboard(ui: dict | None = None, *, pending_payg_review: int = 0) -> InlineKeyboardMarkup:
    """Representatives; PAYG charges waiting for a decision add their own button, only while there is one."""
    from app.bot.reply_keyboards import (
        REPLY_ACTION_ADM_RES_ADD,
        REPLY_ACTION_ADM_RES_APPS,
        REPLY_ACTION_ADM_RES_LIST,
        REPLY_ACTION_ADM_RES_SEARCH,
        _admin_resellers_submenu_entries,
    )

    cb_map = {
        REPLY_ACTION_ADM_RES_LIST: "adm:resellers:list:0",
        REPLY_ACTION_ADM_RES_SEARCH: "adm:resellers:search",
        REPLY_ACTION_ADM_RES_APPS: "adm:resapp:list",
        REPLY_ACTION_ADM_RES_ADD: "adm:resellers:add",
    }
    buttons = [
        _ikb(
            text,
            callback_data=cb_map[key],
            ui=ui,
            action=key,
            style_id=key, style_fallback="primary",
        )
        for key, text in _admin_resellers_submenu_entries(ui)
        if key in cb_map
    ]
    lead = _take_lead(buttons, "adm:resellers:search")
    add = _take_lead(buttons, "adm:resellers:add")
    if add is not None:
        buttons.insert(min(1, len(buttons)), add)
    if pending_payg_review > 0:
        buttons.append(_hub_entry_button(ui, PAYG_REVIEW, badge=pending_payg_review))
    return _pack_hub_keyboard(buttons, ui, back_callback=ADMIN_HOME_CALLBACK, lead=lead)


@editable_screen("a.settings")
def admin_settings_hub_keyboard(ui: dict | None = None, *, payment_warning: bool = False) -> InlineKeyboardMarkup:
    """One button per subject; «⚠️» marks the payment button while customers cannot pay at all."""

    def section(label_key: str, callback: str, *, warn: bool = False) -> InlineKeyboardButton:
        text = _t(ui, label_key)
        return _ikb(
            f"{text} ⚠️" if warn else text,
            callback_data=callback,
            ui=ui,
            label_key=label_key,
            style_id=label_key.removeprefix("btn_"),
        )

    search = _ikb(
        _t(ui, "btn_adm_st_find"),
        callback_data=COMMAND_CENTER_SETTINGS_CALLBACK,
        ui=ui,
        label_key="btn_adm_st_find",
        style_id="adm_st_find",
    )
    sections = [
        section("btn_adm_st_menu", APPEARANCE_CALLBACK),
        section("btn_adm_st_shop", "adm:st:sec:shop"),
        section("btn_adm_st_texts", "adm:st:sec:texts"),
        section("btn_adm_st_pay", "adm:st:sec:pay", warn=payment_warning),
        section("btn_adm_st_buy", "adm:st:sec:buy"),
        section("btn_adm_st_trial", "adm:st:sec:trial"),
        section("btn_adm_st_access", "adm:st:sec:access"),
        section("btn_adm_st_loyalty", "adm:st:sec:loyalty"),
        section("btn_adm_st_limits", "adm:st:sec:limits"),
        section("btn_adm_st_support", "adm:st:sec:support"),
        section("btn_adm_st_notify", "adm:st:sec:notify"),
        section("btn_adm_st_resellers", "adm:st:sec:resellers"),
        _hub_entry_button(ui, SERVER_DOOR),
        _hub_entry_button(ui, BACKUP),
        _hub_entry_button(ui, ADMIN_QUICK_LINKS),
    ]
    # Search and the menu editor stay first, alone, whatever row layout the owner saved for the sections.
    # The command center is on the admin home, so it is not repeated here.
    rows = [[search], [_hub_entry_button(ui, EDIT_MODE)], *arrange_buttons(_pairs(sections), ui)]
    rows.append(_hub_back_row(ui, callback_data=ADMIN_HOME_CALLBACK))
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen("a.backup")
def admin_backup_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    cb_map = {
        "backup_create": "adm:backup:create:noenv",
        "backup_create_env": "adm:backup:create:env",
        "backup_upload": "adm:backup:upload",
        "backup_refresh": "nv:adm:backup",
    }
    from app.bot.reply_keyboards import _admin_backup_submenu_entries

    buttons = [
        _ikb(
            text,
            callback_data=cb_map[key],
            ui=ui,
            action=key,
            style_id=key, style_fallback="primary",
        )
        for key, text in _admin_backup_submenu_entries(ui)
        if key in cb_map
    ]
    # Upkeep that used to sit in the system hub: backup schedule, service ownership and cleanup.
    buttons.extend(
        [
            _hub_entry_button(ui, BACKUP_SETTINGS),
            _hub_entry_button(ui, SERVICE_SHOP_REVIEW),
            _hub_entry_button(ui, ADMIN_SERVICE_CLEANUP),
            _hub_entry_button(ui, ADMIN_ORDER_PURGE),
            _hub_entry_button(ui, ADMIN_SERVER_TOOLS),
        ]
    )
    lead = _take_lead(buttons, cb_map["backup_create"])
    return _pack_hub_keyboard(buttons, ui, back_callback=SETTINGS_HUB_CALLBACK, lead=lead)


@editable_screen("a.broadcast")
def admin_broadcast_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """«✍️ پیام جدید» on top (its audience is the next step), then campaigns, history and channels."""
    from app.bot.marketing_panels import CAMPAIGN_PANEL_CALLBACK

    # Campaigns were merged into group messages; their list opens from here.
    campaigns = _ikb(
        _t(ui, "btn_adm_campaigns"),
        callback_data=CAMPAIGN_PANEL_CALLBACK,
        ui=ui,
        label_key="btn_adm_campaigns",
        style_id="adm_campaigns",
    )
    buttons = [campaigns, _hub_entry_button(ui, BROADCAST_HISTORY), _hub_entry_button(ui, ADMIN_CHANNELS)]
    return _pack_hub_keyboard(
        buttons, ui, back_callback=ADMIN_HOME_CALLBACK, lead=_hub_entry_button(ui, NEW_BROADCAST)
    )


@editable_screen("a.broadcast.new")
def admin_broadcast_audience_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    """Who receives the new group message: the saved audiences, then a targeted list."""
    from app.bot.reply_keyboards import _admin_broadcast_submenu_entries

    buttons = [
        _ikb(
            text,
            callback_data=f"adm:broadcast:aud:{key.replace('bc_aud_', '', 1)}",
            ui=ui,
            action=key,
            style_id=key,
        )
        for key, text in _admin_broadcast_submenu_entries(ui)
        if key.startswith("bc_aud_")
    ]
    buttons.append(_ikb(TARGETED_LABEL, callback_data=PLATFORM_LIST, ui=ui, style_id="bc_targeted", style_fallback=""))
    return _pack_hub_keyboard(buttons, ui, back_callback=BROADCAST_HUB_CALLBACK)


@editable_screen("a.plans")
def admin_plans_audience_hub_keyboard(
    ui: dict | None = None, *, pending_deliveries: int = 0, pending_payments: int = 0
) -> InlineKeyboardMarkup:
    """«📦 فروش و پلن‌ها»: the plan catalogue, then orders and payment receipts."""
    from app.bot.reply_keyboards import (
        REPLY_ACTION_ADM_PLANS_AUD_RESELLERS,
        REPLY_ACTION_ADM_PLANS_AUD_USERS,
        _admin_plans_audience_entries,
    )

    cb_map = {
        REPLY_ACTION_ADM_PLANS_AUD_USERS: "nv:adm:plans:aud:users",
        REPLY_ACTION_ADM_PLANS_AUD_RESELLERS: "nv:adm:plans:aud:resellers",
    }
    buttons = [
        _ikb(
            text,
            callback_data=cb_map[key],
            ui=ui,
            action=key,
            style_id=key, style_fallback="primary",
        )
        for key, text in _admin_plans_audience_entries(ui)
        if key in cb_map
    ]
    buttons.extend([_hub_entry_button(ui, ORDERS, badge=pending_deliveries), _hub_entry_button(ui, RECEIPTS, badge=pending_payments)])
    return _pack_hub_keyboard(buttons, ui, back_callback=ADMIN_HOME_CALLBACK)



def _plans_kind_screen_id(audience: str, *_args: object, **_kwargs: object) -> str:
    return f"a.plans.{audience}"


@editable_screen(_plans_kind_screen_id)
def admin_plans_audience_keyboard(
    audience: str,
    ui: dict | None = None,
    *,
    plan_rows: list[list[InlineKeyboardButton]] | None = None,
    pager: list[InlineKeyboardButton] | None = None,
) -> InlineKeyboardMarkup:
    """One audience's plans: «افزودن پلن», that audience's catalog, a page of plan rows, «بازگشت» to the hub.

    The catalog buttons carry the audience, so its categories are listed and «بازگشت» returns here.
    """
    from app.bot.reply_keyboards import (
        REPLY_ACTION_ADM_PLANS_ADD,
        REPLY_ACTION_ADM_PLANS_ADDONS,
        REPLY_ACTION_ADM_PLANS_CATEGORIES,
        _admin_plans_list_entries,
    )

    cb_map = {
        REPLY_ACTION_ADM_PLANS_ADD: "nv:adm:ra:adm_plans_add",
        REPLY_ACTION_ADM_PLANS_CATEGORIES: f"{OPEN_CATEGORIES_PREFIX}{audience}",
        REPLY_ACTION_ADM_PLANS_ADDONS: OPEN_ADDONS_CALLBACK,
    }
    actions = [
        _ikb(text, callback_data=cb_map[key], ui=ui, action=key, style_id=key, style_fallback="primary")
        for key, text in _admin_plans_list_entries(ui, audience)
        if key in cb_map
    ]
    lead = _take_lead(actions, "nv:adm:ra:adm_plans_add")
    rows = arrange_buttons(_lead_then_pairs(lead, actions), ui)
    rows.extend(plan_rows or [])
    if pager:
        rows.append(pager)
    rows.append(_hub_back_row(ui, callback_data="nv:adm:plans"))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def admin_plans_add_type_hub_keyboard(
    audience: str, ui: dict | None = None
) -> InlineKeyboardMarkup:
    from app.bot.reply_keyboards import _admin_plans_add_type_entries

    buttons = [
        _ikb(
            text,
            callback_data=f"nv:adm:ra:{key}",
            ui=ui,
            action=key,
            style_id=key, style_fallback="primary",
        )
        for key, text in _admin_plans_add_type_entries(audience, ui)
    ]
    back = (
        "nv:adm:plans:aud:resellers"
        if audience == "resellers"
        else "nv:adm:plans:aud:users"
    )
    return _pack_hub_keyboard(buttons, ui, back_callback=back)


@editable_screen("r.settings")
def reseller_settings_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    from app.bot.reply_keyboards import _reseller_settings_submenu_entries

    buttons = [
        _ikb(
            text,
            callback_data=f"nv:res:ra:{key}",
            ui=ui,
            action=key,
            style_id=key,
        )
        for key, text in _reseller_settings_submenu_entries(ui)
    ]
    return _pack_hub_keyboard(buttons, ui, back_callback=back_callback_for("res_settings"))


@editable_screen("r.plans")
def reseller_plans_hub_keyboard(ui: dict | None = None) -> InlineKeyboardMarkup:
    from app.bot.reply_keyboards import _reseller_plans_submenu_entries

    buttons = [
        _ikb(
            text,
            callback_data=f"nv:res:ra:{key}",
            ui=ui,
            action=key,
            style_id=key,
        )
        for key, text in _reseller_plans_submenu_entries(ui)
    ]
    lead = _take_lead(buttons, "nv:res:ra:res_plan_add")
    return _pack_hub_keyboard(buttons, ui, back_callback=back_callback_for("res_plans"), lead=lead)


def _service_button(ui: dict | None, label_key: str, fallback: str, callback_data: str, style_id: str, **kw: Any):
    return _ikb(
        _t(ui, label_key) or fallback, callback_data=callback_data, ui=ui, label_key=label_key, style_id=style_id, **kw
    )


@dataclass(frozen=True, slots=True)
class ServiceCardOptions:
    """The per-service actions «⚙️ بیشتر» may show; each stays hidden unless the service and the shop allow it.

    ``freeze`` is «pause» or «resume» and ``transfer`` is «start» or «cancel», as their services decide.
    """

    wireguard: bool = False
    emergency: bool = False
    link_reset: bool = False
    freeze: str | None = None
    transfer: str | None = None
    cancel: bool = False
    reserve: bool = False


def _service_option_buttons(sid: int, ui: dict | None, options: ServiceCardOptions) -> list[InlineKeyboardButton]:
    """The optional actions in their default order, only those this service has."""
    buttons: list[InlineKeyboardButton] = []
    if options.reserve:
        buttons.append(_service_button(ui, "btn_svc_reserve", "📌 رزرو بسته", f"svc:rsv:{sid}", "svc_reserve"))
    if options.wireguard:
        buttons.append(_service_button(ui, "btn_svc_wireguard", "🔐 فایل WireGuard", f"svc:wg:{sid}", "svc_wireguard"))
    if options.emergency:
        buttons.append(_service_button(ui, "btn_svc_emergency", "🆘 سرویس اضطراری", f"svc:emg:{sid}", "svc_emergency"))
    if options.link_reset:
        buttons.append(
            _service_button(ui, "btn_svc_link_reset", "🔗 تغییر لینک اشتراک", f"svc:lnk:{sid}", "svc_link_reset")
        )
    if options.freeze == "pause":
        buttons.append(_service_button(ui, "btn_svc_freeze", "⏸ توقف موقت سرویس", f"svc:frz:{sid}", "svc_freeze"))
    elif options.freeze == "resume":
        buttons.append(_service_button(ui, "btn_svc_unfreeze", "▶️ ادامهٔ سرویس", f"svc:frzres:{sid}", "svc_freeze"))
    if options.transfer == "start":
        buttons.append(_service_button(ui, "btn_svc_transfer", "🔁 انتقال به شخص دیگر", f"svc:trn:{sid}", "svc_transfer"))
    elif options.transfer == "cancel":
        buttons.append(
            _service_button(ui, "btn_svc_transfer_cancel", "✖️ لغو لینک انتقال", f"svc:trnx:{sid}", "svc_transfer")
        )
    if options.cancel:
        buttons.append(_service_button(ui, "btn_svc_cancel", "📝 درخواست لغو", f"svc:cancel:{sid}", "svc_cancel"))
    return buttons


@editable_screen("c.service")
def service_card_keyboard(service_id: int, ui: dict | None = None, *, ended: bool = False) -> InlineKeyboardMarkup:
    """The main actions of one service card; the rest of them live on «⚙️ بیشتر».

    An ``ended`` service (expired, volume finished, disabled) gets «تمدید» in its own color,
    green by default, since renewing is what the customer came for.
    """
    sid = int(service_id)
    renew_style = (INACTIVE_RENEW_STYLE_ID, "success") if ended else ("svc_renew", "primary")
    actions: list[list[InlineKeyboardButton]] = [
        [
            _service_button(
                ui, "btn_renew", "🔄 تمدید", f"svc:renew:{sid}", renew_style[0], style_fallback=renew_style[1]
            ),
            _service_button(ui, "btn_svc_addon", "➕ حجم / زمان", f"svc:addon:{sid}", "svc_addon", style_fallback="primary"),
        ],
        [
            _service_button(ui, "btn_sub_link", "🔗 لینک و QR", f"svc:link:{sid}", "svc_link"),
            _service_button(
                ui, "btn_guides", _t(ui, "btn_guide") or "📘 آموزش اتصال", f"guide:svc:{sid}", "guides",
                style_fallback="primary",
            ),
        ],
        [
            # Hidden while the shop has automatic renewal off (auto_renew_settings).
            *([_service_button(ui, "btn_svc_auto", "🔂 تمدید خودکار", f"svc:auto:{sid}", "svc_auto")]
              if offered_actions(ui or {}) else []),
            _service_button(ui, "btn_svc_more", "⚙️ بیشتر", f"svc:more:{sid}", "svc_more"),
        ],
    ]
    rows = arrange_buttons(actions, ui)
    rows.append([_service_button(ui, "btn_back", "⬅️ بازگشت", SERVICES_LIST_CALLBACK, "back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@editable_screen("c.service_more")
def service_more_keyboard(
    service_id: int, ui: dict | None = None, *, options: ServiceCardOptions | None = None
) -> InlineKeyboardMarkup:
    """«⚙️ بیشتر» of a service card: the optional actions this service has, then delete on its own row."""
    sid = int(service_id)
    actions = [[_service_button(ui, "btn_svc_name", "✏️ نام‌گذاری سرویس", f"{SERVICE_NAME_PREFIX}{sid}", "svc_name")]]
    actions.extend([button] for button in _service_option_buttons(sid, ui, options or ServiceCardOptions()))
    actions.append(
        [_service_button(ui, "btn_svc_delete", "🗑 حذف سرویس", f"svc:delask:{sid}", "svc_delete", style_fallback="danger")]
    )
    rows = arrange_buttons(actions, ui)
    rows.append([_service_button(ui, "btn_back", "⬅️ بازگشت", f"svc:view:{sid}", "back")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def services_page(services: list, page_index: int = 0) -> Page:
    return page_of(services, page_index, SERVICES_PAGE_SIZE)


@editable_screen("c.services")
def services_list_keyboard(
    services: list,
    ui: dict | None = None,
    *,
    reseller_capacity_label: str | None = None,
    allow_import: bool = False,
    page_index: int = 0,
    frozen_ids: Collection[int] = (),
    held_ids: Collection[int] = (),
) -> InlineKeyboardMarkup:
    """One page of the customer's services (in ``load_service_list`` order); long lists get a pager and a search."""
    from app.bot.keyboards import services_keyboard
    from app.bot.service_import_ui import add_existing_row

    page = services_page(services, page_index)
    base = services_keyboard(
        page.items, ui, reseller_capacity_label=reseller_capacity_label, frozen_ids=frozen_ids, held_ids=held_ids
    )
    rows = list(base.inline_keyboard)
    if page.is_split:
        rows.append(pager_row(page, SERVICES_LIST_CALLBACK))
        rows.append(
            [InlineKeyboardButton(text=SEARCH_SERVICES_TEXT, callback_data=SERVICES_SEARCH_CALLBACK)]
        )
    if allow_import:
        rows.append(add_existing_row(ui))
    rows.append(
        [
            _ikb(
                _t(ui, "btn_back") or "⬅️ بازگشت",
                callback_data="menu:home",
                ui=ui,
                label_key="btn_back",
                style_id="back",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)

