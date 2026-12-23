"""«🤖 دستیار هوشمند»: the owner writes an ordinary sentence and gets a short answer with buttons to open or confirm.

Only the platform owner on the platform bot has it. Every tap and message checks the switch again, so a
button on an old message does nothing once the assistant is off. Rules live in ``assistant_chat``.
"""

from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.admin_menu_entries import PASARGUARD_HUB_CALLBACK
from app.bot.handlers.account_hold_bot import owner_staff
from app.bot.handlers.command_center import CommandViewer, load_command_viewer
from app.bot.handlers.reply_nav import open_admin_home
from app.bot.hub_entries import ASSISTANT_CALLBACK
from app.bot.nav_input import (
    CancelEntry, ask_text, cancel_callback, delete_user_message, register_cancel_code, try_legacy_cancel,
)
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.db.session import SessionLocal
from app.services import bot_feedback_texts as feedback
from app.services.assistant_actions import ActionStatus, Asker
from app.services.assistant_cards import Card, CardKind
from app.services.assistant_chat import OFF, Answer, AssistantProblem, Problem, ask, decide_change, new_chat_key
from app.services.assistant_queries import Place, ToolScope
from app.services.assistant_settings import load_config
from app.services.assistant_tools import ROW_ID_MAX
from app.services.command_data_search import is_subscription_link
from app.services.command_search import search_commands

logger = logging.getLogger(__name__)
router = Router(name="assistant")

CANCEL_CODE = "ai"
NEW_CHAT_CALLBACK = "ai:new"
APPROVE_PREFIX, REJECT_PREFIX = "ai:do:", "ai:no:"
CHAT_KEY = "assistant_chat"
BUTTON_TEXT_MAX = 60
CALLBACK_BYTES_MAX = 64
# Together with eight results and a notice these stay under Telegram's 4096 characters.
ANSWER_TEXT_MAX = 2300
LINE_TITLE_MAX = 60
LINE_DETAILS_MAX = 110
FAILED = "کاری انجام نشد؛ دوباره امتحان کنید."
WORKING = "⏳ در حال بررسی…"
PROMPT = (
    "<b>🤖 دستیار هوشمند</b>\n\n"
    "بپرسید یا بخواهید…\n"
    "مثلاً «لیست پلن‌ها»، «فروش این هفته»، «کارت به کارت روشن است؟» یا «به سرویس علی رضایی ۵ گیگ اضافه کن».\n\n"
    "هیچ تغییری بدون دکمهٔ «تأیید» شما انجام نمی‌شود.\n"
    "شماره تلفن، کارت و لینک اشتراک برای هوش مصنوعی فرستاده نمی‌شود."
)
SETUP_HINT = "مدل را در وب‌پنل وصل کنید: تنظیمات سیستم ← دستیار هوشمند."
CARD_ICONS: dict[CardKind, str] = {
    CardKind.CUSTOMER: "👤", CardKind.RESELLER: "🤝", CardKind.SERVICE: "📦", CardKind.ORDER: "🧾",
    CardKind.PAYMENT: "💳", CardKind.TICKET: "🎫", CardKind.REPORT: "📈", CardKind.PLACE: "📂",
    CardKind.PLAN: "🏷", CardKind.SETTING: "⚙️", CardKind.PANEL: "🖥", CardKind.ACTION: "✏️",
}
STATUS_ICONS: dict[str, str] = {ActionStatus.DONE.value: "✅", ActionStatus.CANCELLED.value: "✖️"}
# A service card carries its customer's id. A payment has no card of its own: the list of open receipts opens.
CARD_CALLBACKS: dict[CardKind, str] = {
    CardKind.CUSTOMER: "adm:users:view:{}", CardKind.RESELLER: "adm:resellers:view:{}",
    CardKind.SERVICE: "adm:users:view:{}", CardKind.ORDER: "adm:order:{}", CardKind.PAYMENT: "adm:payments",
    CardKind.TICKET: "adm:ticket:{}", CardKind.REPORT: "adm:reports:{}",
    CardKind.PLAN: "adm:plan:view:{}", CardKind.PANEL: PASARGUARD_HUB_CALLBACK,
}


class AssistantStates(StatesGroup):
    question = State()


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def card_callback(card: Card) -> str:
    if card.kind in (CardKind.PLACE, CardKind.SETTING):
        target = card.target
    else:
        target = CARD_CALLBACKS[card.kind].format(card.target if card.kind is CardKind.REPORT else card.entity_id)
    return target if len(target.encode()) <= CALLBACK_BYTES_MAX else ""


def _decision_row(card: Card, *, is_only: bool) -> list[InlineKeyboardButton]:
    """«تأیید» and «لغو» of one prepared change; with several of them each names its own."""
    name = "" if is_only else f" {card.title}"
    return [
        InlineKeyboardButton(text=_short(f"✅ تأیید{name}", BUTTON_TEXT_MAX), callback_data=f"{APPROVE_PREFIX}{card.entity_id}"),
        InlineKeyboardButton(text="✖️ لغو", callback_data=f"{REJECT_PREFIX}{card.entity_id}"),
    ]


def card_buttons(cards: tuple[Card, ...]) -> list[list[InlineKeyboardButton]]:
    """One button per result; two results that open the same screen share the first one's button."""
    rows: dict[str, list[InlineKeyboardButton]] = {}
    changes = [card for card in cards if card.kind is CardKind.ACTION]
    for card in cards:
        if card.kind is CardKind.ACTION:
            if card.target == ActionStatus.PENDING.value:
                rows[f"{APPROVE_PREFIX}{card.entity_id}"] = _decision_row(card, is_only=len(changes) == 1)
            continue
        callback = card_callback(card)
        if not callback or callback in rows:
            continue
        text = " · ".join(part for part in (f"{CARD_ICONS[card.kind]} {card.title}", card.badge or card.subtitle) if part)
        rows[callback] = [InlineKeyboardButton(text=_short(text, BUTTON_TEXT_MAX), callback_data=callback)]
    return list(rows.values())


def _footer(ui: dict[str, str]) -> list[InlineKeyboardButton]:
    return [
        InlineKeyboardButton(text="🆕 گفتگوی تازه", callback_data=NEW_CHAT_CALLBACK),
        kb.back_button(ui, cancel_callback(CANCEL_CODE)),
    ]


def card_line(card: Card) -> str:
    # A waiting change has its buttons instead of the word, and its details are what the owner confirms: never cut.
    is_change = card.kind is CardKind.ACTION
    details = card.subtitle if is_change else _short(
        " · ".join(part for part in (card.subtitle, card.badge) if part), LINE_DETAILS_MAX
    )
    return f"• <b>{html.escape(_short(card.title, LINE_TITLE_MAX))}</b>" + (f"\n{html.escape(details)}" if details else "")


def answer_panel(answer: Answer, ui: dict[str, str]) -> tuple[str, InlineKeyboardMarkup]:
    """The answer, its results as lines and buttons; everything from a customer or a model is escaped."""
    parts = [html.escape(_short(answer.text, ANSWER_TEXT_MAX)), "\n".join(card_line(card) for card in answer.cards)]
    if answer.notice:
        parts.append(f"<i>{html.escape(answer.notice)}</i>")
    return "\n\n".join(part for part in parts if part), InlineKeyboardMarkup(
        inline_keyboard=[*card_buttons(answer.cards), _footer(ui)]
    )


async def _asker(session: AsyncSession, db_user: BotUser, viewer: CommandViewer) -> Asker:
    def find_places(query: str) -> list[Place]:
        return [Place(e.label, e.path, e.target) for e in search_commands(viewer.entries, query)]

    return Asker(f"bot:{int(db_user.telegram_id)}", ToolScope(None, find_places, await owner_staff(session, db_user)))


async def _owner_viewer(session: AsyncSession, db_user: BotUser, is_reseller_bot: bool) -> CommandViewer | None:
    """The owner's own catalogue; None for everyone else and on every shop bot."""
    if is_reseller_bot:
        return None
    return await load_command_viewer(session, db_user, is_reseller_bot=False, reseller_owner_id=None)


@router.callback_query(F.data.in_({ASSISTANT_CALLBACK, NEW_CHAT_CALLBACK}))
async def open_assistant(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext, is_reseller_bot: bool = False
) -> None:
    """Show the prompt with a fresh chat; opening it sends nothing to a provider."""
    viewer = await _owner_viewer(session, db_user, is_reseller_bot)
    if viewer is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    if not (await load_config(session)).enabled:
        await callback.answer(OFF, show_alert=True)
        return
    await callback.answer()
    await state.update_data(**{CHAT_KEY: new_chat_key()})
    await ask_text(
        callback, state, prompt=PROMPT, cancel_code=CANCEL_CODE, fsm_state=AssistantStates.question, edit=True,
        cancel_button=kb.back_button(viewer.ui, cancel_callback(CANCEL_CODE)),
    )


@router.message(AssistantStates.question)
async def answer_question(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, is_reseller_bot: bool = False
) -> None:
    question = (message.text or "").strip()
    if kb.is_cancel_text(question) and await try_legacy_cancel(
        message, state, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=None
    ):
        return
    viewer = await _owner_viewer(session, db_user, is_reseller_bot)
    if viewer is None:
        await state.clear()
        await message.answer(feedback.NO_ACCESS_REPLY)
        return
    chat_key = str((await state.get_data()).get(CHAT_KEY) or "")
    if is_subscription_link(question):
        await delete_user_message(message)
    asker = await _asker(session, db_user, viewer)
    await session.commit()  # no transaction stays open while a provider answers
    waiting = await message.answer(WORKING)
    markup = InlineKeyboardMarkup(inline_keyboard=[_footer(viewer.ui)])
    try:
        body, markup = answer_panel(await ask(SessionLocal, asker, question, chat_key=chat_key), viewer.ui)
    except AssistantProblem as problem:
        body = html.escape(str(problem))
        if problem.kind is Problem.SETUP:
            body = f"{body}\n{SETUP_HINT}"
        if problem.kind is Problem.OFF:
            await state.clear()
    except Exception:  # last resort: the waiting line must not stay forever
        logger.exception("assistant question failed")
        body = FAILED
    await safe_edit_text(waiting, body, reply_markup=markup)


def _without_decided(markup: InlineKeyboardMarkup | None, action_id: int) -> InlineKeyboardMarkup:
    """The message's buttons without the decided change's row, so what is left still works."""
    gone = f"{APPROVE_PREFIX}{action_id}"
    rows = markup.inline_keyboard if markup else []
    return InlineKeyboardMarkup(inline_keyboard=[row for row in rows if all(b.callback_data != gone for b in row)])


@router.callback_query(F.data.startswith(APPROVE_PREFIX) | F.data.startswith(REJECT_PREFIX))
async def decide_prepared_change(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, is_reseller_bot: bool = False
) -> None:
    """Apply or drop one prepared change; the message then says what happened."""
    viewer = await _owner_viewer(session, db_user, is_reseller_bot)
    number = str(callback.data).rpartition(":")[2]
    if viewer is None or not number.isascii() or not number.isdigit() or int(number) > ROW_ID_MAX:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    asker = await _asker(session, db_user, viewer)
    await session.commit()  # applying may wait for PasarGuard
    try:
        card = await decide_change(
            SessionLocal, asker, int(number), approve=str(callback.data).startswith(APPROVE_PREFIX)
        )
    except (ValueError, AssistantProblem) as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer(card.badge)
    if not isinstance(callback.message, Message):
        return
    result = f"{STATUS_ICONS.get(card.target, '⚠️')} <b>{html.escape(card.badge)}</b>\n{html.escape(card.subtitle)}"
    await safe_edit_text(
        callback.message, f"{callback.message.html_text}\n\n{result}",
        reply_markup=_without_decided(callback.message.reply_markup, int(number)),
    )


async def _reopen_home(
    message: Message, session: AsyncSession, db_user: BotUser, state: FSMContext, *,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    await open_admin_home(message, session, db_user, state, push=False, is_reseller_bot=False)


register_cancel_code(CANCEL_CODE, CancelEntry(reopen=_reopen_home))
