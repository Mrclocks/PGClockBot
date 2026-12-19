"""«🧹 پاکسازی صف رسید» under the staff receipt list: pick an age, confirm, reject in one go.

Three taps, each re-resolving the actor's queue (``queue_lists.resolve_scope``) and its permission:
the age picker, a confirmation that shows how many receipts and how much money the clear rejects,
and the run itself, with or without a notice to each customer. The rules live in
``receipt_queue_clear``; this module only parses the callback and renders the screens.
"""
from __future__ import annotations

import logging
import re

from aiogram import F, Router
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.handlers.queue_lists import (
    RECEIPTS,
    QueueScope,
    clear_callback,
    list_callback,
    resolve_scope,
)
from app.bot.tg_utils import safe_edit_text
from app.config import get_settings
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import receipt_queue_clear as clearing
from app.services.formatting import format_toman
from app.services.numbers import to_fa_digits

logger = logging.getLogger(__name__)
router = Router(name="receipt_queue_clear")

CLEAR_PATTERN = re.compile(r"^oq:([ps]):rx(?::(1|7|30|all)(?::([ns]))?)?$")
NOTIFY, SILENT = "n", "s"
TITLE = "🧹 <b>پاکسازی صف رسید</b>"
AGE_LABELS = {
    "1": "رسیدهای قدیمی‌تر از ۱ روز",
    "7": "رسیدهای قدیمی‌تر از ۷ روز",
    "30": "رسیدهای قدیمی‌تر از ۳۰ روز",
    "all": "همهٔ رسیدهای صف",
}
PICKER_TEXT = (
    f"{TITLE}\n\n"
    "رسیدهایی که انتخاب کنید «رد» می‌شوند و از صف بیرون می‌روند. "
    "هیچ رسیدی حذف نمی‌شود و همه در گزارش‌ها و سابقهٔ پرداخت می‌مانند.\n\n"
    "کدام رسیدها پاک شوند؟"
)
NOTHING_TO_CLEAR = "رسیدی با این شرط در صف نیست. ✅"
BACK_TO_LIST = "↩️ بازگشت به لیست رسیدها"


def _back_row(scope: QueueScope) -> list[InlineKeyboardButton]:
    return [InlineKeyboardButton(text=BACK_TO_LIST, callback_data=list_callback(scope, RECEIPTS))]


def picker_markup(scope: QueueScope) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text=label, callback_data=clear_callback(scope, age))] for age, label in AGE_LABELS.items()]
    rows.append(_back_row(scope))
    return InlineKeyboardMarkup(inline_keyboard=rows)


def confirm_text(age: str, preview: clearing.ClearPreview) -> str:
    amount = to_fa_digits(format_toman(preview.amount, get_settings().currency))
    lines = [
        TITLE,
        "",
        f"{AGE_LABELS[age]}: <b>{to_fa_digits(preview.count)}</b> رسید، جمع {amount}",
        "",
        "این رسیدها رد می‌شوند و سفارش هر کدام «ردشده» می‌شود. اگر مشتری واقعاً پرداخت کرده باشد، "
        "باید از پشتیبانی پیگیری کند. این کار برگشت ندارد.",
    ]
    if preview.count > clearing.CLEAR_BATCH:
        lines.append(
            f"\nهر بار حداکثر {to_fa_digits(clearing.CLEAR_BATCH)} رسید پاک می‌شود؛ برای بقیه دوباره بزنید."
        )
    return "\n".join(lines)


def confirm_markup(scope: QueueScope, age: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="❌ رد و خبر به مشتری‌ها", callback_data=clear_callback(scope, age, NOTIFY))],
        [InlineKeyboardButton(text="🔕 رد بدون پیام به مشتری", callback_data=clear_callback(scope, age, SILENT))],
        [InlineKeyboardButton(text="↩️ بازگشت", callback_data=clear_callback(scope))],
    ])


def result_text(result: clearing.ClearResult, *, notified: bool) -> str:
    lines = [TITLE, "", f"✅ {to_fa_digits(result.rejected)} رسید رد شد."]
    if result.rejected and notified:
        lines.append("پیام رد به مشتری‌ها در صف ارسال قرار گرفت و کم‌کم فرستاده می‌شود.")
    if result.skipped:
        lines.append(f"{to_fa_digits(result.skipped)} رسید در همین لحظه بررسی شده بود و دست نخورد.")
    if result.remaining:
        lines.append(f"{to_fa_digits(result.remaining)} رسید دیگر با همین شرط مانده است.")
    return "\n".join(lines)


def result_markup(scope: QueueScope, age: str, result: clearing.ClearResult) -> InlineKeyboardMarkup:
    rows = []
    if result.remaining:
        rows.append([InlineKeyboardButton(text="🧹 ادامهٔ پاکسازی", callback_data=clear_callback(scope, age))])
    rows.append(_back_row(scope))
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _show_confirm(message: Message, session: AsyncSession, scope: QueueScope, age: str) -> None:
    preview = await clearing.preview_clear(session, shop_id=scope.shop_id, days=clearing.parse_age(age))
    if not preview.count:
        await safe_edit_text(message, f"{TITLE}\n\n{NOTHING_TO_CLEAR}", reply_markup=picker_markup(scope))
        return
    await safe_edit_text(message, confirm_text(age, preview), reply_markup=confirm_markup(scope, age))


async def _run_clear(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, scope: QueueScope, age: str, mode: str
) -> None:
    await callback.answer("در حال پاکسازی…")
    result = await clearing.clear_receipts(
        session, shop_id=scope.shop_id, days=clearing.parse_age(age),
        reviewer_tg=int(db_user.telegram_id), notify=mode == NOTIFY,
    )
    logger.info(
        "receipt queue cleared shop=%s age=%s rejected=%s skipped=%s by=%s",
        scope.shop_id, age, result.rejected, result.skipped, db_user.id,
    )
    if callback.message:
        await safe_edit_text(
            callback.message, result_text(result, notified=mode == NOTIFY),
            reply_markup=result_markup(scope, age, result),
        )
    await clearing.sync_cleared_cards(session, result.rejected_ids, bot=callback.bot)


@router.callback_query(F.data.regexp(CLEAR_PATTERN))
async def receipt_queue_clear(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    side, age, mode = CLEAR_PATTERN.match(callback.data or "").groups()
    scope = await resolve_scope(
        session, db_user, side, RECEIPTS, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id
    )
    if scope is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    if mode:
        await _run_clear(callback, session, db_user, scope, age, mode)
        return
    await callback.answer()
    if not callback.message:
        return
    if age:
        await _show_confirm(callback.message, session, scope, age)
    else:
        await safe_edit_text(callback.message, PICKER_TEXT, reply_markup=picker_markup(scope))
