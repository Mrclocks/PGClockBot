"""Shop bot: the terms a representative's customers agree to before asking for a sales panel."""

from __future__ import annotations

import html
import logging
from typing import Any

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import keyboards as kb
from app.bot.form_wizard import BotContext, Step, Wizard, register_wizard, start_callback
from app.bot.handlers.reseller_reps import child_manager
from app.bot.nav_inline import present_nav_panel
from app.bot.nav_input import CLEAR_ANSWER, QuickAnswer
from app.bot.sub_representative_entries import SALES_CALLBACK, TERMS_CALLBACK
from app.services.child_packages import own_profile
from app.services.child_sales_fields import TERMS_BUTTON, TERMS_DEFAULTS
from app.services.child_terms import SalesTerms, clean_button, clean_terms, save_terms, terms_of
from app.services.db_safe import rollback_quiet
from app.services.user_errors import domain_error_text

logger = logging.getLogger(__name__)
router = Router(name="child_terms_bot")

NO_ACCESS = "مدیریت زیرمجموعه برای این حساب فعال نیست"
FAILED = "انجام نشد؛ چند لحظه بعد دوباره تلاش کنید"
SWITCH, AGAIN = f"{TERMS_CALLBACK}:on", f"{TERMS_CALLBACK}:again"
TERMS_LINES = (
    "📜 <b>قوانین پنل فروش</b>",
    "خریدار پیش از ثبت درخواست این متن را می‌بیند و می‌پذیرد.",
    "",
    "نمایش: <b>{state}</b>",
    "دکمهٔ موافقت: <b>{button}</b>",
    "پذیرش دوباره بعد از تغییر متن: <b>{again}</b>",
    "",
)
NO_TEXT = "متنی نوشته نشده و چیزی پرسیده نمی‌شود."
# Telegram takes 4096 characters; the longest terms fit beside the lines above unless escaping made them longer.
PREVIEW_MAX = 1500
DEFAULT_WORD = QuickAnswer(TERMS_DEFAULTS[TERMS_BUTTON], TERMS_DEFAULTS[TERMS_BUTTON])


def _word(is_on: bool) -> str:
    return "روشن" if is_on else "خاموش"


def terms_text(terms: SalesTerms) -> str:
    text = "\n".join(TERMS_LINES).format(
        state=_word(terms.is_on), button=html.escape(terms.button), again=_word(terms.asks_again)
    )
    shown = terms.text if len(terms.text) <= PREVIEW_MAX else f"{terms.text[:PREVIEW_MAX]}…"
    return f"{text}\n{html.escape(shown) or NO_TEXT}"


def terms_markup(terms: SalesTerms) -> InlineKeyboardMarkup:
    def button(text: str, data: str) -> InlineKeyboardButton:
        return InlineKeyboardButton(text=text, callback_data=data)

    return InlineKeyboardMarkup(inline_keyboard=[
        [button(f"نمایش قوانین: {_word(terms.is_on)}", SWITCH)],
        [button("📝 متن قوانین", start_callback(TERMS_WIZARD)), button("متن دکمه", start_callback(BUTTON_WIZARD))],
        [button(f"پذیرش دوباره: {_word(terms.asks_again)}", AGAIN)],
        [kb.back_button(None, SALES_CALLBACK)],
    ])


def _parse_terms(raw: str) -> str:
    return "" if raw.strip() == CLEAR_ANSWER.value else clean_terms(raw)


async def _save_text(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    saved = await save_terms(session, staff, str(values["terms"]))
    return "قوانین ذخیره شد." if saved.text else "قوانین پاک شد."


async def _save_button(session: AsyncSession, staff: Any, values: dict[str, Any]) -> str:
    await save_terms(session, staff, button=str(values["button"]))
    return "متن دکمه ذخیره شد."


TERMS_WIZARD = register_wizard(Wizard(
    key="kidterms", title="قوانین پنل فروش", intro=TERMS_LINES[1],
    steps=(Step("terms", "قوانین", "متن قوانین را بفرستید.", parse=_parse_terms, quick=(CLEAR_ANSWER,)),),
    authorize=child_manager, submit=_save_text, back=lambda _staff: TERMS_CALLBACK,
    labels={"terms": lambda value: value or "ندارد"},
))
BUTTON_WIZARD = register_wizard(Wizard(
    key="kidtbtn", title="دکمهٔ موافقت", intro="خریدار با این دکمه قوانین را می‌پذیرد.",
    steps=(Step("button", "متن دکمه", "متن دکمه را بفرستید.", parse=clean_button, quick=(DEFAULT_WORD,)),),
    authorize=child_manager, submit=_save_button, back=lambda _staff: TERMS_CALLBACK,
))


@router.callback_query(F.data.in_({TERMS_CALLBACK, SWITCH, AGAIN}))
async def child_terms_cb(
    callback: CallbackQuery, session: AsyncSession, db_user: Any,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    staff = await child_manager(session, BotContext(db_user, is_reseller_bot, reseller_owner_id))
    if staff is None or callback.message is None:
        await callback.answer(NO_ACCESS, show_alert=True)
        return
    try:
        terms = await terms_of(session, int((await own_profile(session, staff)).user_id))
        if callback.data == SWITCH:
            terms = await save_terms(session, staff, is_on=not terms.is_on)
        elif callback.data == AGAIN:
            terms = await save_terms(session, staff, asks_again=not terms.asks_again)
        await present_nav_panel(callback.message, text=terms_text(terms), inline=terms_markup(terms))
    except (ValueError, PermissionError) as exc:
        await rollback_quiet(session)
        await callback.answer(domain_error_text(exc), show_alert=True)
        return
    except (SQLAlchemyError, OSError):
        logger.exception("sub-representation terms action failed")
        await rollback_quiet(session)
        await callback.answer(FAILED, show_alert=True)
        return
    await callback.answer()
