"""The text a customer sends as the receipt of a card transfer, or beside its photo.

Every text is kept with its payment. A receipt without a photo has ``TEXT_RECEIPT`` as its
``Payment.receipt_file_id``, so every list of waiting receipts counts it like a photo receipt; it is never a Telegram
file. A text proves nothing by itself: the facts read from it only help the person who decides, and anything unusual in
it keeps the receipt away from automatic approval.
"""

from __future__ import annotations

import hashlib
import html
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DepositRecord, Order, Payment, PaymentReceiptText
from app.services.deposit_matching import SOURCE_BOT, STATUS_REVIEW
from app.services.deposit_text import DepositFacts, names_a_deposit, paid_on_text, read_deposit_text
from app.services.numbers import to_fa_digits
from app.services.shop_scope import payment_shop_clause

TEXT_RECEIPT = "text"
TEXT_LIMIT = 1500
MAX_TEXTS = 5
# A longer text is sent in full under the review card, so the card itself stays readable.
CARD_TEXT_LIMIT = 300
SAME_TEXT_LIMIT = 3
CUSTOMER_ACTOR = "متن رسید مشتری"

NO_PHOTO_NOTE = "ℹ️ این رسید عکس ندارد؛ واریز را در حساب بانک ببینید و بعد تأیید کنید."


def is_text_receipt(payment: Payment) -> bool:
    """A receipt the customer opened with a text; it never has a photo in ``receipt_file_id``."""
    return payment.receipt_file_id == TEXT_RECEIPT


def clean_text(raw: str | None) -> str:
    """The customer's text as it is kept: no control characters, no empty lines, bounded."""
    printable = "".join(char for char in str(raw or "") if char == "\n" or char.isprintable() or char == "\u200c")
    lines = [" ".join(line.split(" ")).strip() for line in printable.split("\n")]
    text = "\n".join(line for line in lines if line)
    return text if len(text) <= TEXT_LIMIT else text[: TEXT_LIMIT - 1] + "…"


def _digest(text: str) -> str:
    return hashlib.sha256("".join(text.split()).encode()).hexdigest()


def facts_line(facts: DepositFacts) -> str:
    parts = []
    if facts.amount:
        parts.append(f"مبلغ {to_fa_digits(f'{facts.amount:,}')} تومان")
    if facts.tracking_number:
        parts.append(f"پیگیری {facts.tracking_number}")
    if facts.card_last4:
        parts.append(f"کارت مقصد {to_fa_digits(facts.card_last4)}")
    if facts.paid_on:
        parts.append(f"تاریخ {paid_on_text(facts.paid_on)}")
    return "، ".join(parts)


@dataclass(frozen=True, slots=True)
class TextCheck:
    """What a person should know about one text before believing it."""

    facts: DepositFacts
    order_amount: int
    same_text_payments: tuple[int, ...] = ()

    @property
    def amount_differs(self) -> bool:
        return self.facts.amount is not None and self.facts.amount != self.order_amount

    @property
    def is_unusual(self) -> bool:
        return self.amount_differs or bool(self.same_text_payments)

    def lines(self) -> list[str]:
        """What was read and what is wrong, as plain-text lines of a bot message."""
        read = [] if self.facts.is_empty else [f"🔎 از متن: {facts_line(self.facts)}"]
        return read + [f"⚠️ {line}" for line in self.warnings()]

    def warnings(self) -> list[str]:
        lines = []
        if self.amount_differs:
            lines.append(f"مبلغ متن ({to_fa_digits(f'{self.facts.amount:,}')} تومان) با مبلغ سفارش ({to_fa_digits(f'{self.order_amount:,}')} تومان) یکی نیست.")
        if self.same_text_payments:
            shown = "، ".join(f"#{to_fa_digits(i)}" for i in self.same_text_payments)
            lines.append(f"همین متن قبلاً برای پرداخت {shown} فرستاده شده است.")
        return lines


async def _same_text_payments(session: AsyncSession, payment: Payment, shop_id: int | None, digest: str) -> tuple[int, ...]:
    """Other payments of this shop that carry the very same text."""
    rows = await session.scalars(
        select(Payment.id)
        .join(Order, Order.id == Payment.order_id, isouter=True)
        .where(
            payment_shop_clause(shop_id), Payment.id != int(payment.id),
            Payment.id.in_(select(PaymentReceiptText.payment_id).where(PaymentReceiptText.digest == digest)),
        )
        .order_by(Payment.id).limit(SAME_TEXT_LIMIT)
    )
    return tuple(int(payment_id) for payment_id in rows)


async def check_text(session: AsyncSession, payment: Payment, shop_id: int | None, text: str) -> TextCheck:
    facts = read_deposit_text(text)
    # Only a text that names a deposit can be reused; two people may well write the same greeting.
    same = await _same_text_payments(session, payment, shop_id, _digest(text)) if names_a_deposit(text) else ()
    return TextCheck(facts, int(payment.amount), same)


async def note_facts(session: AsyncSession, payment: Payment, shop_id: int | None, facts: DepositFacts) -> None:
    """Fill what is still unknown about the deposit; what staff typed stays. Nothing after the decision."""
    read = {"tracking_number": facts.tracking_number, "card_last4": facts.card_last4, "paid_on": facts.paid_on}
    if not any(read.values()) or int(payment.amount or 0) <= 0:
        return
    query = insert(DepositRecord).values(
        shop_id=shop_id, source=SOURCE_BOT, status=STATUS_REVIEW, amount=int(payment.amount), method=payment.method,
        payment_id=int(payment.id), payment_ref=int(payment.id), order_ref=payment.order_id, actor=CUSTOMER_ACTOR, **read,
    )
    await session.execute(query.on_conflict_do_update(
        index_elements=["payment_id"], index_where=DepositRecord.payment_id.is_not(None),
        set_={name: func.coalesce(getattr(DepositRecord, name), query.excluded[name]) for name in read},
        where=DepositRecord.status == STATUS_REVIEW,
    ))


async def keep_text(session: AsyncSession, payment: Payment, text: str, *, note: str | None = None) -> bool:
    """Keep one text of ``payment``; False when it was already there or there are too many. Commits."""
    count = await session.scalar(
        select(func.count(PaymentReceiptText.id)).where(PaymentReceiptText.payment_id == int(payment.id))
    )
    if int(count or 0) >= MAX_TEXTS:
        return False
    added = await session.scalar(
        insert(PaymentReceiptText)
        .values(payment_id=int(payment.id), text=text, digest=_digest(text), review_note=note)
        .on_conflict_do_nothing(index_elements=["payment_id", "digest"])
        .returning(PaymentReceiptText.id)
    )
    await session.commit()
    return added is not None


async def texts_of_payments(session: AsyncSession, payment_ids: list[int]) -> dict[int, list[str]]:
    """The texts of a page of payments in the order they were sent, in one query."""
    if not payment_ids:
        return {}
    rows = await session.execute(
        select(PaymentReceiptText.payment_id, PaymentReceiptText.text)
        .where(PaymentReceiptText.payment_id.in_([int(i) for i in payment_ids]))
        .order_by(PaymentReceiptText.id)
    )
    found: dict[int, list[str]] = {}
    for payment_id, text in rows:
        found.setdefault(int(payment_id), []).append(text)
    return found


async def texts_of(session: AsyncSession, payment_id: int) -> list[str]:
    return (await texts_of_payments(session, [int(payment_id)])).get(int(payment_id), [])


async def has_deposit_text(session: AsyncSession, payment_id: int) -> bool:
    """A kept text already names the deposit, so only the photo is missing."""
    return any(names_a_deposit(text) for text in await texts_of(session, payment_id))


async def is_unusual_text(session: AsyncSession, payment: Payment, shop_id: int | None) -> bool:
    """Whether a person must see this receipt because of its text, whatever automatic approval says."""
    if is_text_receipt(payment):
        return True
    checks = [await check_text(session, payment, shop_id, text) for text in await texts_of(session, int(payment.id))]
    return any(check.is_unusual for check in checks)


async def text_warnings(session: AsyncSession, payment: Payment, shop_id: int | None) -> list[str]:
    """What staff should check about the payment's texts, as plain text without repeats."""
    lines: list[str] = []
    for text in await texts_of(session, int(payment.id)):
        lines += (await check_text(session, payment, shop_id, text)).warnings()
    return list(dict.fromkeys(lines))


def _quoted(text: str) -> str:
    return f"📝 متن مشتری:\n{html.escape(text)}"


async def staff_text_note(session: AsyncSession, payment: Payment, shop_id: int | None) -> str | None:
    """The texts and what was read from them, as Telegram HTML for a review card; None without a text."""
    texts = await texts_of(session, int(payment.id))
    blocks = [NO_PHOTO_NOTE] if is_text_receipt(payment) else []
    for text in texts:
        is_long = len(text) > CARD_TEXT_LIMIT
        check = await check_text(session, payment, shop_id, text)
        shown = text[:CARD_TEXT_LIMIT] + "…" if is_long else text
        blocks.append("\n".join([_quoted(shown), *(html.escape(line) for line in check.lines())]))
    return "\n\n".join(blocks) or None


async def mark_shown_on_card(session: AsyncSession, payment_id: int) -> None:
    """The review card about to be sent shows these texts in full, so they are not sent under it again. Commits."""
    await session.execute(
        update(PaymentReceiptText)
        .where(
            PaymentReceiptText.payment_id == int(payment_id), PaymentReceiptText.forwarded_at.is_(None),
            func.length(PaymentReceiptText.text) <= CARD_TEXT_LIMIT,
        )
        .values(forwarded_at=datetime.now(timezone.utc))
        .execution_options(synchronize_session=False)
    )
    await session.commit()


async def claim_unsent_texts(session: AsyncSession, payment_id: int) -> list[tuple[str, str | None]]:
    """Texts (each with its note) staff have not seen under their cards yet, claimed once. Commits."""
    rows = (await session.execute(
        update(PaymentReceiptText)
        .where(PaymentReceiptText.payment_id == int(payment_id), PaymentReceiptText.forwarded_at.is_(None))
        .values(forwarded_at=datetime.now(timezone.utc))
        .returning(PaymentReceiptText.id, PaymentReceiptText.text, PaymentReceiptText.review_note)
        .execution_options(synchronize_session=False)
    )).all()
    await session.commit()
    return [(text, note) for _row_id, text, note in sorted(rows, key=lambda row: row[0])]
