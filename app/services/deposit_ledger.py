"""The shop's list of bank deposits that were already used, and the rule that uses each one once.

Every approved payment writes its deposit here in the transaction that approves it, and support staff write down
the deposits of sales they made by hand. Before a receipt is approved or a hand sale is recorded, the deposit is
looked up under a per-shop lock, so two people (or the bot and a person) cannot use it at the same moment.

A gateway confirmed its own payment, so its deposit is written down but never refused. Nothing gives a deposit
back by itself: a voided payment may have been refunded outside the panel. An authorized person releases it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from sqlalchemy import Select, String, cast, delete, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import DepositImage, DepositRecord, Order, Payment, PaymentMethod, PaymentStatus
from app.services.deposit_matching import (
    DELIVERING,
    ROW_ID_MAX,
    SOURCE_BOT,
    SOURCE_MANUAL,
    STATUS_RELEASED,
    STATUS_REVIEW,
    STATUS_USED,
    DepositEvidence,
    DepositMatch,
    counted_matches,
    in_shop,
    photos_of_payment,
)
from app.services.deposit_settings import DEPOSIT_DEFAULTS, DepositRules, rules_from
from app.services.list_query import ilike_pattern
from app.services.shop_scope import payment_shop_id
from app.services.staff_audit import StaffActor, add_staff_action
from app.services.users import get_setting_values

PERMISSION = "deposits"
OVERRIDE_PERMISSION = "deposit_override"

# Payments whose money reaches the shop's bank card, so the same receipt could be shown to a person.
COUNTED_METHODS = frozenset({
    PaymentMethod.CARD.value, PaymentMethod.GATEWAY.value, PaymentMethod.PSP.value,
    PaymentMethod.BBC.value, PaymentMethod.CARDPAY.value,
})
PURPOSES = {"new": "سرویس تازه", "renew": "تمدید سرویس", "other": "دیگر"}
STATUS_LABELS = {STATUS_USED: "مصرف‌شده", STATUS_RELEASED: "آزادشده", STATUS_REVIEW: "در حال بررسی"}
CUSTOMER_MAX, NOTE_MAX = 120, 255
PAGE_SIZE = 30
AUTOMATIC_ACTOR = "تأیید خودکار"

NOT_FOUND = "این واریز پیدا نشد"
NEEDS_PROOF = "شمارهٔ پیگیری یا تصویر رسید را وارد کنید؛ فقط با مبلغ نمی‌شود واریز را شناخت"
NEEDS_TRACKING = "اول شمارهٔ پیگیری این رسید را در «بررسی واریز» ثبت کنید."

# Namespace for ``pg_advisory_xact_lock(namespace, shop)``; any constant unique to this module.
_LOCK_NAMESPACE = 0x1870


class DepositError(ValueError):
    """A rule of the ledger was broken; the message is safe to show staff."""


class DepositAlreadyUsed(DepositError):
    """The deposit was counted before; ``matches`` says where."""

    def __init__(self, matches: list[DepositMatch]) -> None:
        self.matches = matches
        super().__init__(f"این واریز قبلاً مصرف شده است: {matches[0].label}، {matches[0].where}.")


class DepositNeedsTracking(DepositError):
    """The shop approves a receipt only after its tracking number was written down."""

    def __init__(self) -> None:
        super().__init__(NEEDS_TRACKING)


@dataclass(frozen=True, slots=True)
class DepositReuse:
    """The decision to accept a deposit that looks used: by an authorized person, or by the bank (no ``by``)."""

    note: str
    by: StaffActor | None = None

    @property
    def actor(self) -> str:
        return self.by.label if self.by else AUTOMATIC_ACTOR


# The bank or its gateway reported this very payment, so the photo the customer also sent decides nothing.
CONFIRMED_BY_BANK = DepositReuse(note="بانک یا درگاه خودش این پرداخت را تأیید کرد")


@dataclass(frozen=True, slots=True)
class ManualDeposit:
    """A deposit support staff write down after selling by hand."""

    evidence: DepositEvidence
    purpose: str
    customer_label: str | None = None
    note: str | None = None


async def shop_rules(session: AsyncSession, shop_id: int | None) -> DepositRules:
    return rules_from(await get_setting_values(session, DEPOSIT_DEFAULTS, reseller_id=shop_id))


async def _lock_shop(session: AsyncSession, shop_id: int | None) -> None:
    """One decision at a time per shop, until the caller's transaction ends."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :shop)"), {"namespace": _LOCK_NAMESPACE, "shop": int(shop_id or 0)}
    )


async def record_of_payment(session: AsyncSession, payment_id: int) -> DepositRecord | None:
    query = select(DepositRecord).where(DepositRecord.payment_id == int(payment_id))
    return await session.scalar(query.execution_options(populate_existing=True))


async def evidence_of_payment(session: AsyncSession, payment: Payment) -> DepositEvidence:
    """The receipt photos of a payment and what staff already read off them."""
    noted = await record_of_payment(session, int(payment.id))
    evidence = DepositEvidence(amount=int(payment.amount), photos=await photos_of_payment(session, int(payment.id)))
    if noted is None:
        return evidence
    return replace(
        evidence, tracking_number=noted.tracking_number, card_last4=noted.card_last4, paid_on=noted.paid_on
    )


def has_photo_receipt(payment: Payment) -> bool:
    """A card receipt a customer sent; a gateway keeps a ``channel:reference`` there instead."""
    receipt = payment.receipt_file_id
    return payment.method == PaymentMethod.CARD.value and bool(receipt) and ":" not in str(receipt)


async def _payment_shop(session: AsyncSession, payment: Payment) -> int | None:
    order = await session.get(Order, int(payment.order_id)) if payment.order_id else None
    return payment_shop_id(payment, order)


async def assert_deposit_unused(session: AsyncSession, payment: Payment, reuse: DepositReuse | None = None) -> None:
    """Refuse to approve a receipt whose deposit was counted before; keeps the shop's lock when it passes.

    Called right before the approval claims the payment. A refusal ends the transaction, so the lock is not held
    while the caller tells people about it.
    """
    with session.no_autoflush:
        # A dirty in-memory status must not reach the row before the approval's own conditional update.
        status = await session.scalar(select(Payment.status).where(Payment.id == int(payment.id)))
    if status != PaymentStatus.PENDING.value or not has_photo_receipt(payment):
        return
    shop_id = await _payment_shop(session, payment)
    rules = await shop_rules(session, shop_id)
    await _lock_shop(session, shop_id)
    evidence = await evidence_of_payment(session, payment)
    problem: DepositError | None = None
    if rules.needs_tracking and not evidence.tracking_number and reuse is not CONFIRMED_BY_BANK:
        problem = DepositNeedsTracking()
    elif rules.blocks_reuse and reuse is None:
        matches = await counted_matches(session, shop_id, evidence, payment_id=int(payment.id))
        certain = [match for match in matches if match.is_certain]
        problem = DepositAlreadyUsed(certain) if certain else None
    if problem is not None:
        await session.commit()
        raise problem


async def count_deposit(
    session: AsyncSession, payment: Payment, *, actor: str | None = None, reuse: DepositReuse | None = None
) -> None:
    """Write the payment's deposit as used, in the caller's transaction. Safe to repeat for one payment."""
    if payment.method not in COUNTED_METHODS or int(payment.amount or 0) <= 0:
        return
    shop_id = await _payment_shop(session, payment)
    evidence = await evidence_of_payment(session, payment)
    # With the guard off (or for a gateway) a repeat is accepted; it says so, and the unique rule lets it in.
    repeats = [match for match in await counted_matches(session, shop_id, evidence, payment_id=int(payment.id))
               if match.is_certain]
    accepted = reuse if repeats else None
    note = accepted.note if accepted else (f"تکراری با {repeats[0].where}؛ جلوگیری خاموش بود" if repeats else None)
    values = {
        "status": STATUS_USED, "amount": int(payment.amount), "actor": (actor or AUTOMATIC_ACTOR)[:128],
        "reuse_note": note[:NOTE_MAX] if note else None, "reuse_by": accepted.actor[:128] if accepted else None,
        "release_note": None, "released_by": None, "released_at": None, "created_at": func.now(),
    }
    record_id = await session.scalar(
        insert(DepositRecord)
        .values(
            shop_id=shop_id, source=SOURCE_BOT, method=payment.method, payment_id=int(payment.id),
            payment_ref=int(payment.id), order_ref=payment.order_id, **values,
        )
        .on_conflict_do_update(
            index_elements=["payment_id"], index_where=DepositRecord.payment_id.is_not(None), set_=values
        )
        .returning(DepositRecord.id)
    )
    await session.execute(delete(DepositImage).where(DepositImage.record_id == record_id))
    await _keep_photos(session, int(record_id), evidence)
    if accepted and accepted.by:
        add_staff_action(
            session, accepted.by, action="deposit_reuse", target_type="payment", target_id=int(payment.id),
            amount=int(payment.amount), reason=accepted.note,
        )


async def _keep_photos(session: AsyncSession, record_id: int, evidence: DepositEvidence) -> None:
    rows = [
        {"record_id": record_id, "file_unique_id": photo.file_unique_id, "sha256": photo.sha256,
         "signature": photo.signature}
        for photo in evidence.photos
    ]
    if rows:
        await session.execute(insert(DepositImage), rows)


async def uncount_deposit(session: AsyncSession, payment_id: int) -> None:
    """The approval was taken back before any money or service moved, so its deposit is free again."""
    await session.execute(
        update(DepositRecord)
        .where(DepositRecord.payment_id == int(payment_id), DepositRecord.status == STATUS_USED)
        .values(status=STATUS_REVIEW, reuse_note=None, reuse_by=None)
        .execution_options(synchronize_session=False)
    )


async def move_deposits(session: AsyncSession, shop_id: int, to_shop: int | None) -> None:
    """A removed shop's orders become another shop's (None = the platform), and so do its deposits; the caller commits.

    ``reuse_note`` keeps a number both of them happen to have from breaking that shop's unique rule; the
    deposits still count as used.
    """
    await session.execute(
        update(DepositRecord).where(DepositRecord.shop_id == int(shop_id))
        .values(shop_id=to_shop, reuse_note=func.coalesce(DepositRecord.reuse_note, "منتقل‌شده از فروشگاه حذف‌شده"))
        .execution_options(synchronize_session=False)
    )


async def move_deposits_to_platform(session: AsyncSession, shop_id: int) -> None:
    await move_deposits(session, shop_id, None)


async def _registered_before(session: AsyncSession, shop_id: int | None, request_key: str) -> DepositRecord | None:
    return await session.scalar(
        select(DepositRecord).where(in_shop(shop_id), DepositRecord.request_key == request_key)
    )


async def register_deposit(
    session: AsyncSession, shop_id: int | None, deposit: ManualDeposit, *,
    actor: StaffActor, request_key: str, reuse: DepositReuse | None = None,
) -> DepositRecord:
    """Write down a hand sale's deposit as used; the caller commits.

    A repeated submit returns the first record. A deposit used before is refused unless ``reuse`` says why.
    """
    evidence = deposit.evidence
    if deposit.purpose not in PURPOSES:
        raise DepositError("نوع فروش را انتخاب کنید")
    if not evidence.amount:
        raise DepositError("مبلغ واریز را وارد کنید")
    if not evidence.tracking_number and not any(photo.file_unique_id or photo.sha256 for photo in evidence.photos):
        raise DepositError(NEEDS_PROOF)
    await _lock_shop(session, shop_id)
    earlier = await _registered_before(session, shop_id, request_key)
    if earlier is not None:
        return earlier
    certain = [match for match in await counted_matches(session, shop_id, evidence) if match.is_certain]
    if certain and reuse is None:
        raise DepositAlreadyUsed(certain)
    record = DepositRecord(
        shop_id=shop_id, source=SOURCE_MANUAL, status=STATUS_USED, amount=int(evidence.amount),
        method=PaymentMethod.CARD.value, tracking_number=evidence.tracking_number, card_last4=evidence.card_last4,
        paid_on=evidence.paid_on, purpose=deposit.purpose, actor=actor.label[:128], request_key=request_key,
        customer_label=_short(deposit.customer_label, CUSTOMER_MAX), note=_short(deposit.note, NOTE_MAX),
        reuse_note=reuse.note[:NOTE_MAX] if certain and reuse else None,
        reuse_by=reuse.actor[:128] if certain and reuse else None,
    )
    session.add(record)
    await session.flush()
    await _keep_photos(session, int(record.id), evidence)
    add_staff_action(
        session, actor, action="deposit_reuse" if record.reuse_note else "deposit_register", target_type="deposit",
        target_id=int(record.id), amount=int(record.amount), reason=record.reuse_note,
    )
    return record


def _short(raw: str | None, limit: int) -> str | None:
    return " ".join(str(raw or "").split())[:limit] or None


async def get_record(session: AsyncSession, shop_id: int | None, record_id: int) -> DepositRecord:
    if not 0 < int(record_id) <= ROW_ID_MAX:
        raise DepositError(NOT_FOUND)
    record = await session.scalar(
        select(DepositRecord)
        .where(DepositRecord.id == int(record_id), in_shop(shop_id), DepositRecord.status != STATUS_REVIEW)
        .execution_options(populate_existing=True)
    )
    if record is None:
        raise DepositError(NOT_FOUND)
    return record


async def release_deposit(
    session: AsyncSession, shop_id: int | None, record_id: int, *, reason: str, actor: StaffActor
) -> None:
    """Let a used deposit be used again; the row stays in the list with the reason. The caller commits."""
    await get_record(session, shop_id, record_id)
    released = await session.scalar(
        update(DepositRecord)
        .where(DepositRecord.id == int(record_id), in_shop(shop_id), DepositRecord.status == STATUS_USED,
               # A service is being made from it right now.
               DepositRecord.delivery_status.is_distinct_from(DELIVERING))
        .values(status=STATUS_RELEASED, release_note=reason[:NOTE_MAX], released_by=actor.label[:128], released_at=func.now())
        .returning(DepositRecord.amount)
        .execution_options(synchronize_session=False)
    )
    if released is None:
        raise DepositError("این واریز قبلاً آزاد شده یا همین حالا در حال تحویل است")
    add_staff_action(
        session, actor, action="deposit_release", target_type="deposit", target_id=int(record_id),
        amount=int(released), reason=reason,
    )


def _filtered(query: Select, shop_id: int | None, *, source: str, status: str, search: str) -> Select:
    query = query.where(in_shop(shop_id), DepositRecord.status != STATUS_REVIEW)
    if source in (SOURCE_BOT, SOURCE_MANUAL):
        query = query.where(DepositRecord.source == source)
    if status in (STATUS_USED, STATUS_RELEASED):
        query = query.where(DepositRecord.status == status)
    if search:
        pattern = ilike_pattern(search)
        columns = (DepositRecord.tracking_number, DepositRecord.customer_label, DepositRecord.note, DepositRecord.actor)
        numbers = (DepositRecord.payment_ref, DepositRecord.order_ref, DepositRecord.amount)
        query = query.where(or_(
            *(column.ilike(pattern, escape="\\") for column in columns),
            *(cast(column, String) == search for column in numbers),
        ))
    return query


async def list_records(
    session: AsyncSession, shop_id: int | None, *, source: str = "", status: str = "", search: str = "",
    page: int = 1, page_size: int = PAGE_SIZE,
) -> tuple[list[DepositRecord], int]:
    filters = {"source": source, "status": status, "search": search}
    total = await session.scalar(_filtered(select(func.count(DepositRecord.id)), shop_id, **filters))
    rows = await session.scalars(
        _filtered(select(DepositRecord), shop_id, **filters)
        .order_by(DepositRecord.id.desc()).limit(page_size).offset((max(page, 1) - 1) * page_size)
    )
    return list(rows), int(total or 0)


async def count_by_kind(session: AsyncSession, shop_id: int | None) -> dict[str, int]:
    """Used deposits of the bot and by hand, and released ones."""
    rows = await session.execute(
        select(DepositRecord.source, DepositRecord.status, func.count())
        .where(in_shop(shop_id), DepositRecord.status != STATUS_REVIEW)
        .group_by(DepositRecord.source, DepositRecord.status)
    )
    counts = {SOURCE_BOT: 0, SOURCE_MANUAL: 0, STATUS_RELEASED: 0}
    for source, status, amount in rows:
        counts[STATUS_RELEASED if status == STATUS_RELEASED else source] += int(amount)
    return counts
