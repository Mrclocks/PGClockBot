"""What the deposit screens of the bot share: who acts, drawing a screen, and the lines about earlier uses."""

from __future__ import annotations

import html
from datetime import date

from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.deposit_entries import DEPOSIT_ROOT
from app.bot.feature_actor import FeatureActor, feature_actor
from app.bot.form_wizard import BotContext
from app.bot.nav_inline import with_inline_back
from app.bot.tg_utils import safe_edit_text
from app.db.models import BotUser
from app.services import bot_feedback_texts as feedback
from app.services import deposit_ledger as ledger
from app.services.authz import authz_from_staff, can_shop
from app.services.date_display import format_date
from app.services.deposit_matching import DepositMatch
from app.services.deposit_text import paid_on_text
from app.services.numbers import to_fa_digits
from app.services.receipt_reject_reasons import reasons_shop
from app.services.staff_audit import StaffActor, actor_from_staff

# Nine digits always fit an id column; a longer number in a forged tap is nobody's row.
ID = r"\d{1,9}"
SHOP_ACTION = "res_deposits"
MATCHES_SHOWN = 4
# In place of a record's id: the sale starts from the draft that is still open in the chat.
DRAFT = 0
# In place of a panel account's id: a new one is made.
NEW_ACCOUNT = 0
Rows = list[list[InlineKeyboardButton]]


async def deposit_actor(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, *,
    is_reseller_bot: bool, reseller_owner_id: int | None, permission: str = ledger.PERMISSION,
) -> FeatureActor | None:
    """Who acts and in which shop, or ``None`` after telling them they may not."""
    actor = await actor_of(
        session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id, permission=permission
    )
    if actor is None:
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
    return actor


async def actor_of(
    session: AsyncSession, db_user: BotUser, *,
    is_reseller_bot: bool, reseller_owner_id: int | None, permission: str = ledger.PERMISSION,
) -> FeatureActor | None:
    return await feature_actor(
        session, BotContext(db_user, is_reseller_bot, reseller_owner_id),
        permission=permission, scope=reasons_shop, shop_action=SHOP_ACTION,
    )


def may(actor: FeatureActor, permission: str) -> bool:
    return can_shop(authz_from_staff(actor.staff), permission)


def staff_actor(actor: FeatureActor) -> StaffActor:
    return actor_from_staff(actor.staff, shop_id=actor.shop_id)


def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text[:64], callback_data=data)


def sale_buttons(record_id: int) -> list[InlineKeyboardButton]:
    """Sell from the open draft (``DRAFT``) or from a deposit that is already written down."""
    return [
        button("➕ اکانت تازه", f"{DEPOSIT_ROOT}:z:{record_id}:{NEW_ACCOUNT}"),
        button("🔄 تمدید اکانت", f"{DEPOSIT_ROOT}:x:{record_id}"),
    ]


def markup_of(rows: Rows, back: str) -> InlineKeyboardMarkup:
    return with_inline_back(InlineKeyboardMarkup(inline_keyboard=rows), None, back)


async def show(callback: CallbackQuery, text: str, rows: Rows, back: str) -> None:
    if callback.message:
        await safe_edit_text(callback.message, text, reply_markup=markup_of(rows, back))


def money(amount: int | None) -> str:
    return f"{to_fa_digits(f'{int(amount):,}')} تومان" if amount else "—"


def day(value: date | None) -> str:
    return to_fa_digits(paid_on_text(value)) if value else "—"


def match_lines(matches: list[DepositMatch]) -> str:
    """The strongest earlier uses, one line each, with the customer's name escaped."""
    lines = []
    for match in matches[:MATCHES_SHOWN]:
        line = f"• <b>{html.escape(match.label)}</b>: {html.escape(match.where)}"
        if match.record is not None:
            line += f"، {money(match.record.amount)}، {format_date(match.record.created_at)}"
            if match.record.customer_label:
                line += f"، {html.escape(match.record.customer_label)}"
        lines.append(line)
    return "\n".join(lines)


def match_buttons(matches: list[DepositMatch]) -> Rows:
    seen = list(dict.fromkeys(int(match.record.id) for match in matches[:MATCHES_SHOWN] if match.record is not None))
    return [[button(f"🔎 واریز {to_fa_digits(record_id)}", f"{DEPOSIT_ROOT}:v:{record_id}")] for record_id in seen]
