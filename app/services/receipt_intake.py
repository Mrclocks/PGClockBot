"""Take what a customer sends as a receipt, a photo, a text or both, into the one review of its payment.

The shop's setting (``receipt_mode``) says what a card transfer needs. While something is missing, the part that came is
kept with the payment and nobody is asked to review it. Once the review is open, every later part joins it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from aiogram import Bot
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Order, Payment, PaymentMethod, PaymentStatus
from app.services.deposit_review import matches_note, matches_of_receipt
from app.services.deposit_text import names_a_deposit, read_deposit_text
from app.services.formatting import format_message
from app.services.payment_receipts import (
    EXTRA_RECEIPT_WINDOW,
    accepts_extra_receipt,
    forward_extra_receipts,
    held_photo,
)
from app.services.receipt_mode import BOTH, MODE_DEFAULTS, PHOTO, ask_receipt, mode_of
from app.services.receipt_texts import check_text, clean_text, has_deposit_text, keep_text, note_facts
from app.services.receipts import hold_photo, shop_of_receipt, submit_receipt, submit_text_receipt
from app.services.shop_scope import payment_shop_clause
from app.services.stale_receipts import photo_receipt_clause
from app.services.users import get_setting_values

JUST_PAYING = timedelta(hours=2)
TEXT_EXAMPLE = "مبلغ: ۲۵۰٬۰۰۰ تومان\nشماره پیگیری: ۱۲۳۴۵۶"
NOT_A_RECEIPT = format_message(
    "📝 این متن رسید نیست",
    "در متن، مبلغ یا شمارهٔ پیگیری پیدا نشد. عکس رسید، متن کامل آن یا پیامک بانک را بفرستید؛ مثل:\n\n"
    f"<code>{TEXT_EXAMPLE}</code>",
)
PHOTO_ONLY = format_message("🖼 عکس رسید لازم است", "برای این پرداخت فقط عکس رسید پذیرفته می‌شود؛ عکس آن را همین‌جا بفرستید.")
TEXT_MISSING = format_message(
    "🖼 عکس رسید ثبت شد",
    "⚠️ هنوز برای بررسی فرستاده نشده است.\nمتن رسید یا پیامک بانک را هم بفرستید (با مبلغ یا شمارهٔ پیگیری).",
)
PHOTO_MISSING = format_message(
    "📝 متن رسید ثبت شد", "⚠️ هنوز برای بررسی فرستاده نشده است.\nعکس رسید را هم همین‌جا بفرستید.",
)
TEXT_ADDED = format_message(
    "✅ متن رسید اضافه شد", "این متن به همان پرداخت اضافه شد و برای بررسی فرستاده شد؛ نیازی به ارسال دوباره نیست.",
)
TEXT_ALREADY_SENT = format_message("✅ رسید ثبت شده", "رسید این پرداخت ثبت شده است؛ منتظر بررسی بمانید.")


@dataclass(frozen=True, slots=True)
class ReceiptPhoto:
    file_id: str
    file_unique_id: str | None = None


@dataclass(frozen=True, slots=True)
class ReceiptAnswer:
    """What to tell the customer (None: already told), and whether the payment now has its receipt."""

    text: str | None
    is_complete: bool


def takes_text(payment: Payment) -> bool:
    """A card transfer a person confirms; a gateway keeps its own ``channel:reference`` there."""
    return payment.method == PaymentMethod.CARD.value and ":" not in (payment.receipt_file_id or "")


async def payment_awaiting_receipt(
    session: AsyncSession, user_id: int, shop_id: int | None, *, for_text: bool = False
) -> Payment | None:
    """The customer's payment in this shop that a receipt sent outside any step belongs to.

    One still waiting for its receipt comes first; otherwise a receipt sent soon after the first one joins that
    payment (a second page, an album). ``for_text`` looks only at payments that take a text.
    """
    since = datetime.now(timezone.utc) - EXTRA_RECEIPT_WINDOW
    query = (
        select(Payment)
        .outerjoin(Order, Order.id == Payment.order_id)
        .where(
            Payment.user_id == int(user_id),
            Payment.status == PaymentStatus.PENDING.value,
            or_(Payment.receipt_file_id.is_(None), Payment.receipt_at >= since),
            # Only a payment of the shop whose bot received the message.
            payment_shop_clause(shop_id),
        )
        .order_by(Payment.receipt_file_id.is_not(None), Payment.id.desc())
        .limit(1)
    )
    if for_text:
        query = query.where(
            Payment.method == PaymentMethod.CARD.value,
            or_(Payment.receipt_file_id.is_(None), photo_receipt_clause()),
        )
    return await session.scalar(query)


async def wants_words(session: AsyncSession, payment: Payment, text: str) -> bool:
    """Whether a message typed outside any step is about this payment's receipt.

    A text that names a deposit is. Any other words get an explanation only while the customer is just paying, so
    an old unpaid order does not answer every message.
    """
    if names_a_deposit(text):
        return True
    if not text.strip()[:1].isalnum():
        # A button of an old keyboard starts with its icon; it is not something the customer wrote.
        return False
    started = payment.created_at
    is_fresh = started is not None and datetime.now(timezone.utc) - started <= JUST_PAYING
    return is_fresh and not payment.receipt_file_id and await receipt_mode_of(session, payment) != PHOTO


async def receipt_mode_of(session: AsyncSession, payment: Payment) -> str:
    """What the payment's own shop accepts for it."""
    shop_id = await shop_of_receipt(session, payment)
    return mode_of(await get_setting_values(session, MODE_DEFAULTS, reseller_id=shop_id), payment.method)


async def take_receipt(
    session: AsyncSession, payment: Payment, *, bot: Bot, user_tg_id: int | None,
    photo: ReceiptPhoto | None = None, text: str | None = None,
) -> ReceiptAnswer:
    """One message of the customer: its photo, its text or a photo with a caption."""
    words = clean_text(text) if takes_text(payment) else ""
    if photo is None and not words:
        return ReceiptAnswer(PHOTO_ONLY, False)
    if payment.receipt_file_id:
        return await _add_to_review(session, payment, photo, words, bot=bot, user_tg_id=user_tg_id)
    mode = await receipt_mode_of(session, payment)
    if photo is None:
        refusal = PHOTO_ONLY if mode == PHOTO else None if names_a_deposit(words) else NOT_A_RECEIPT
        if refusal:
            return ReceiptAnswer(refusal, False)
    if words:
        await _keep(session, payment, words)
    if mode == BOTH:
        return await _complete_both(session, payment, photo, bot=bot, user_tg_id=user_tg_id)
    return await _submit(session, payment, photo, bot=bot, user_tg_id=user_tg_id)


async def _keep(session: AsyncSession, payment: Payment, words: str, *, is_late: bool = False) -> bool:
    """Keep the text with its facts; a text that joins an open review also says what its deposit matches."""
    shop_id = await shop_of_receipt(session, payment)
    check = await check_text(session, payment, shop_id, words)
    await note_facts(session, payment, shop_id, read_deposit_text(words))
    lines = check.lines()
    if is_late:
        lines.append(matches_note(await matches_of_receipt(session, payment, shop_id) or []) or "")
    return await keep_text(session, payment, words, note="\n".join(line for line in lines if line) or None)


async def _submit(
    session: AsyncSession, payment: Payment, photo: ReceiptPhoto | None, *, bot: Bot, user_tg_id: int | None
) -> ReceiptAnswer:
    if photo is not None:
        answer = await submit_receipt(
            session, payment, bot=bot, file_id=photo.file_id, file_unique_id=photo.file_unique_id, user_tg_id=user_tg_id,
        )
    else:
        try:
            answer = await submit_text_receipt(session, payment, bot=bot, user_tg_id=user_tg_id)
        except ValueError:
            # Another message of the same customer opened the review meanwhile; the kept text joins it.
            await session.refresh(payment)
            await forward_extra_receipts(session, int(payment.id), bot=bot)
            answer = TEXT_ALREADY_SENT
    await session.refresh(payment)
    return ReceiptAnswer(answer, bool(payment.receipt_file_id))


async def _complete_both(
    session: AsyncSession, payment: Payment, photo: ReceiptPhoto | None, *, bot: Bot, user_tg_id: int | None
) -> ReceiptAnswer:
    """The shop wants the photo and the text; open the review only when both are here."""
    if not await has_deposit_text(session, int(payment.id)):
        refusal = await hold_photo(
            session, payment, bot=bot, file_id=photo.file_id, file_unique_id=photo.file_unique_id
        ) if photo else None
        return ReceiptAnswer(refusal or TEXT_MISSING, False)
    if photo is None:
        held = await held_photo(session, int(payment.id))
        if held is None:
            return ReceiptAnswer(PHOTO_MISSING, False)
        photo = ReceiptPhoto(*held)
    return await _submit(session, payment, photo, bot=bot, user_tg_id=user_tg_id)


async def _add_to_review(
    session: AsyncSession, payment: Payment, photo: ReceiptPhoto | None, words: str, *, bot: Bot, user_tg_id: int | None
) -> ReceiptAnswer:
    """The payment already has a receipt: a photo or a text joins it."""
    is_open = accepts_extra_receipt(payment, now=datetime.now(timezone.utc))
    is_added = bool(words) and is_open and (photo is not None or names_a_deposit(words)) and await _keep(
        session, payment, words, is_late=True
    )
    if photo is not None:
        return await _submit(session, payment, photo, bot=bot, user_tg_id=user_tg_id)
    if is_added:
        await forward_extra_receipts(session, int(payment.id), bot=bot)
        return ReceiptAnswer(TEXT_ADDED, True)
    return ReceiptAnswer(TEXT_ALREADY_SENT, True)


async def web_receipt_problem(session: AsyncSession, payment: Payment, *, has_photo: bool, text: str) -> str | None:
    """Why a receipt sent at once (Mini App, web panel) is not enough yet, in plain text; None when it is."""
    mode = await receipt_mode_of(session, payment)
    is_text = mode != PHOTO and (
        names_a_deposit(text) if text else await has_deposit_text(session, int(payment.id))
    )
    if (has_photo and is_text) if mode == BOTH else (has_photo or is_text):
        return None
    if text and mode != PHOTO and not is_text:
        return "در متن رسید، مبلغ یا شمارهٔ پیگیری پیدا نشد؛ متن کامل رسید یا پیامک بانک را بنویسید"
    return ask_receipt(mode)


async def keep_receipt_text(session: AsyncSession, payment: Payment, text: str) -> None:
    """Keep the text of a receipt whose photo is on its way, so the review opens with both."""
    words = clean_text(text)
    if words and takes_text(payment):
        await _keep(session, payment, words)
