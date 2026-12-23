"""«واریزها» in the bot (web ``/deposits``): the list of used deposits, one record, and releasing it.

Seeing needs ``deposits`` and releasing ``deposit_override``, checked again on each tap. The shop comes from the
bot the update arrived on, never from callback data. Rules live in ``app.services.deposit_ledger``.

Callback data: ``dep:l:<all|manual|bot|released>:<page>`` list, ``dep:v:<record>`` record, ``dep:R:<record>`` release.
"""

from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.admin_menu_entries import SALES_HUB_CALLBACK
from app.bot.deposit_common import ID, Rows, button, day, deposit_actor, may, money, sale_buttons, show, staff_actor
from app.bot.deposit_entries import DEPOSIT_LIST_CALLBACK, DEPOSIT_ROOT
from app.bot.feature_actor import FeatureActor
from app.bot.handlers.action_reason import ask_reason, take_reason
from app.bot.reseller_hub_groups import GROUP_CALLBACK_PREFIX
from app.db.models import BotUser, DepositRecord
from app.services import bot_feedback_texts as feedback
from app.services import deposit_ledger as ledger
from app.services.date_display import format_date
from app.services.db_safe import rollback_quiet
from app.services.deposit_delivery import CHECK, DELIVERED, DELIVERING, DELIVERY_LABELS, is_deliverable
from app.services.deposit_matching import SOURCE_BOT, SOURCE_MANUAL, STATUS_RELEASED, STATUS_USED
from app.services.formatting import format_message, info_block, kv_line
from app.services.hand_sale import can_check
from app.services.numbers import to_fa_digits
from app.services.shop_manual_adjust import parse_reason

router = Router(name="deposit_bot")

PAGE_SIZE = 8
SHOP_BACK = f"{GROUP_CALLBACK_PREFIX}sales"
KINDS = {SOURCE_MANUAL: "ثبت دستی", SOURCE_BOT: "ربات", STATUS_RELEASED: "آزادشده"}


def _row_label(record: DepositRecord) -> str:
    mark = "↩️ " if record.status == STATUS_RELEASED else ("⚠️ " if record.delivery_status == CHECK else "")
    who = record.customer_label or "فروش دستی" if record.source == SOURCE_MANUAL else f"پرداخت {to_fa_digits(record.payment_ref)}"
    return f"{mark}{money(record.amount)} · {who}"


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:l:[a-z]{{1,12}}:\d{{1,4}}$"))
async def show_list(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await deposit_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    await callback.answer()
    _root, _view, raw_kind, raw_page = callback.data.split(":")
    kind, page = raw_kind if raw_kind in KINDS else "all", max(1, int(raw_page))
    found, total = await ledger.list_records(
        session, actor.shop_id, source=kind if kind in (SOURCE_MANUAL, SOURCE_BOT) else "",
        status=kind if kind == STATUS_RELEASED else "", page=page, page_size=PAGE_SIZE,
    )
    counts = await ledger.count_by_kind(session, actor.shop_id)
    rows: Rows = [[button("🛍 فروش دستی و بررسی رسید", f"{DEPOSIT_ROOT}:n")]]
    rows.append([
        button(f"{'✅ ' if key == kind else ''}{label} ({to_fa_digits(counts[key])})", f"{DEPOSIT_ROOT}:l:{'all' if key == kind else key}:1")
        for key, label in KINDS.items()
    ])
    rows += [[button(_row_label(record), f"{DEPOSIT_ROOT}:v:{record.id}")] for record in found]
    pages = [
        button(label, f"{DEPOSIT_ROOT}:l:{kind}:{number}")
        for label, number, exists in (("◀️ قبلی", page - 1, page > 1), ("بعدی ▶️", page + 1, page * PAGE_SIZE < total))
        if exists
    ]
    if pages:
        rows.append(pages)
    body = "رسیدهای تأییدشدهٔ ربات خودشان اینجا ثبت می‌شوند. برای فروش دستی هم رسید را همین‌جا بفرستید تا دوباره استفاده نشود."
    if not found:
        body += "\n\nواریزی در این فهرست نیست."
    await show(callback, format_message("🏦 واریزها", body), rows, SALES_HUB_CALLBACK if actor.shop_id is None else SHOP_BACK)


def _record_text(record: DepositRecord) -> str:
    is_manual = record.source == SOURCE_MANUAL
    lines = [
        kv_line("💵", "مبلغ", money(record.amount)),
        kv_line("📌", "منبع", "ثبت دستی" if is_manual else f"ربات، پرداخت {to_fa_digits(record.payment_ref)}"),
        kv_line("🔖", "وضعیت", ledger.STATUS_LABELS[record.status]),
        kv_line("📅", "ثبت", f"{format_date(record.created_at, with_time=True)}، {html.escape(record.actor)}"),
    ]
    optional = (
        ("🔢", "شمارهٔ پیگیری", f"<code>{html.escape(record.tracking_number)}</code>" if record.tracking_number else None),
        ("🗓", "تاریخ واریز", day(record.paid_on) if record.paid_on else None),
        ("💳", "کارت شما", to_fa_digits(record.card_last4) if record.card_last4 else None),
        ("🛒", "بابت", ledger.PURPOSES.get(record.purpose or "")),
        ("👤", "مشتری", html.escape(record.customer_label or "")),
        ("📝", "یادداشت", html.escape(record.note or "")),
        ("⚠️", "پذیرفتن تکراری", html.escape(record.reuse_note or "")),
        ("↩️", "علت آزاد کردن", html.escape(record.release_note or "")),
        ("📦", "پلن", html.escape(record.plan_name or "") if record.delivery_status else None),
        ("🔐", "اکانت", f"<code>{html.escape(record.panel_username)}</code>" if record.delivery_status and record.panel_username else None),
        ("🚚", "تحویل", DELIVERY_LABELS.get(record.delivery_status or "")),
    )
    lines += [kv_line(icon, label, value) for icon, label, value in optional if value]
    text = info_block(lines)
    if record.delivery_status == CHECK:
        text += "\n\n⚠️ نتیجهٔ تحویل معلوم نیست؛ شاید اکانت ساخته یا تمدید شده باشد."
    if record.delivery_note and record.delivery_status in (None, CHECK):
        text += f"\n\n❌ آخرین خطا: {html.escape(record.delivery_note)}"
    return format_message(f"🧾 واریز {to_fa_digits(record.id)}", text)


async def render_record(callback: CallbackQuery, session: AsyncSession, actor: FeatureActor, record_id: int) -> None:
    """Draw one record; raises ``DepositError`` when it is not this shop's."""
    record = await ledger.get_record(session, actor.shop_id, record_id)
    rows: Rows = []
    if is_deliverable(record):
        rows.append(sale_buttons(int(record.id)))
        rows.append([button("👤 تحویل به مشتری ربات", f"{DEPOSIT_ROOT}:d:{record.id}")])
    if record.delivery_status == DELIVERED and record.panel_user_id:
        rows.append([button("🔗 لینک و QR اکانت", f"{DEPOSIT_ROOT}:w:{record.id}")])
    if record.delivery_status in (CHECK, DELIVERING) and can_check(record):
        rows.append([button("🔎 بررسی در پنل", f"{DEPOSIT_ROOT}:K:{record.id}")])
    elif record.delivery_status in (CHECK, DELIVERING):
        rows.append([button("🔁 تحویل نشده؛ اجازهٔ تلاش دوباره", f"{DEPOSIT_ROOT}:y:{record.id}")])
    if record.status == STATUS_USED and may(actor, ledger.OVERRIDE_PERMISSION):
        rows.append([button("↩️ آزاد کردن واریز", f"{DEPOSIT_ROOT}:R:{record.id}")])
    await show(callback, _record_text(record), rows, DEPOSIT_LIST_CALLBACK)


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:v:{ID}$"))
async def show_record(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await deposit_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    try:
        await render_record(callback, session, actor, int(callback.data.split(":")[2]))
    except ledger.DepositError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()


@router.callback_query(F.data.regexp(rf"^{DEPOSIT_ROOT}:R:{ID}$"))
async def release(
    callback: CallbackQuery, session: AsyncSession, db_user: BotUser, state: FSMContext | None = None,
    is_reseller_bot: bool = False, reseller_owner_id: int | None = None,
) -> None:
    actor = await deposit_actor(callback, session, db_user, is_reseller_bot=is_reseller_bot, reseller_owner_id=reseller_owner_id)
    if actor is None:
        return
    if not may(actor, ledger.OVERRIDE_PERMISSION):
        await callback.answer(feedback.NO_ACCESS, show_alert=True)
        return
    reason = await take_reason(state, callback)
    if reason is None:
        await ask_reason(callback, state, label="علت آزاد کردن واریز (همین رسید دوباره پذیرفته می‌شود)")
        return
    record_id = int(callback.data.split(":")[2])
    try:
        await ledger.release_deposit(session, actor.shop_id, record_id, reason=parse_reason(reason), actor=staff_actor(actor))
        await session.commit()
        await render_record(callback, session, actor, record_id)
    except ValueError as exc:
        await rollback_quiet(session)
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer("واریز آزاد شد ✅", show_alert=True)
